import re

import pandas as pd
import plotly.graph_objects as go
import pytest
from protein_sequencing.plotting.common import PlotResult
from protein_sequencing.preprocessing import ModificationSite, PreprocessingResult
from protein_sequencing.protein import SequencePosition
from tests.paths import TEST_FASTA_PATH, TEST_PEPTIDES_PATH, TEST_PTM_VISUALIZATION_PATH
from tests.protzilla.data_analysis.ptm_visualization.ptm_vis_test_utils import (
    get_evidence_df,
    get_metadata_df,
    mock_settings_file,
)

from backend.protzilla.data_analysis.ptm_visualization.ptm_bar_plot import (
    create_bar_ptm_visualization,
)
from backend.protzilla.data_analysis.ptm_visualization.ptm_details_plot import (
    create_details_ptm_visualization,
)
from backend.protzilla.data_analysis.ptm_visualization.ptm_overview_plot import (
    get_detected_modifications,
)
from backend.protzilla.data_analysis.ptm_visualization.ptm_vis_utils import (
    IN_PLOT_COLUMN,
    get_modification_table_with_group_counts,
)

GFAP_PATH = TEST_PTM_VISUALIZATION_PATH / "P14136"
GFAP_EVIDENCE_FILE_PATH = TEST_PEPTIDES_PATH / "evidence_P14136.txt"
GFAP_FASTA_FILE_PATH = TEST_FASTA_PATH / "uniprotkb_P14136.fasta"
GFAP_REGIONS_FILE_PATH = GFAP_PATH / "regions.csv"
GFAP_METADATA_FILE_PATH = GFAP_PATH / "metadata.csv"
Q_VALUE_THRESHOLD = 0.01

PHOSPHO = ModificationSite("Phospho", "S", SequencePosition(8))
CITRULLINATION = ModificationSite("Citrullination", "R", SequencePosition(153))
UBIQUITINATION = ModificationSite("GG", "K", SequencePosition(155))


@pytest.fixture
def result():
    """Two AD samples and one CTR sample, with one "was this PTM detected" flag per sample and site."""
    samples = ["ad1", "ad2", "ctr1"]
    modifications = pd.DataFrame(
        [[True, False, True], [True, True, False], [False, True, False]],
        index=samples,
        columns=[PHOSPHO, CITRULLINATION, UBIQUITINATION],
    )
    return PreprocessingResult(
        sample_groups=pd.Series(["AD", "AD", "CTR"], index=samples),
        modifications=modifications,
        cleavages=pd.DataFrame(index=samples),
    )


def plot_result(plotted_sites=(), shown_groups=("AD", "CTR")) -> PlotResult:
    return PlotResult(go.Figure(), [], list(plotted_sites), list(shown_groups))


def row(table: pd.DataFrame, location: int) -> pd.Series:
    return table[table["Location"] == location].iloc[0]


class TestModificationTableWithGroupCounts:
    @staticmethod
    def test_counts_samples_in_which_ptm_was_detected(result):
        table = get_modification_table_with_group_counts(result, plot_result())

        assert row(table, 8)["AD (n=2)"] == 2
        assert row(table, 8)["CTR (n=1)"] == 0
        assert row(table, 153)["AD (n=2)"] == 1
        assert row(table, 153)["CTR (n=1)"] == 1
        assert row(table, 155)["AD (n=2)"] == 1

    @staticmethod
    def test_only_shown_groups_get_a_column(result):
        table = get_modification_table_with_group_counts(
            result, plot_result(shown_groups=["CTR"])
        )

        assert list(table.columns) == [
            "Location",
            "Amino Acid",
            "Modification",
            "Isoform",
            IN_PLOT_COLUMN,
            "CTR (n=1)",
        ]

    @staticmethod
    def test_in_plot_marks_only_the_sites_the_plot_draws(result):
        table = get_modification_table_with_group_counts(
            result, plot_result(plotted_sites=[PHOSPHO, CITRULLINATION])
        )

        in_plot = dict(zip(table["Location"], table[IN_PLOT_COLUMN]))
        assert in_plot == {8: True, 153: True, 155: False}

    @staticmethod
    def test_table_describes_the_sites(result):
        table = get_modification_table_with_group_counts(result, plot_result())

        assert row(table, 153)[["Amino Acid", "Modification", "Isoform"]].tolist() == [
            "R",
            "Citrullination",
            "general",
        ]


class TestGroupCountsInPlotOutput:
    """
    The group counts are added by the plot methods rather than the calculation method, because only
    the plots know which sites and groups end up in the figure.
    """

    @staticmethod
    @pytest.fixture(scope="class")
    def base_modification_df():
        return get_detected_modifications(
            get_evidence_df(GFAP_EVIDENCE_FILE_PATH),
            Q_VALUE_THRESHOLD,
            GFAP_FASTA_FILE_PATH,
            GFAP_REGIONS_FILE_PATH,
        )["modification_df"]

    @staticmethod
    @pytest.fixture(scope="class")
    def plot_kwargs():
        return dict(
            psm_df=get_evidence_df(GFAP_EVIDENCE_FILE_PATH),
            evidence_file_q_value_threshold=Q_VALUE_THRESHOLD,
            fasta_file_path=GFAP_FASTA_FILE_PATH,
            regions_file_path=GFAP_REGIONS_FILE_PATH,
            metadata_df=get_metadata_df(GFAP_METADATA_FILE_PATH),
            metadata_column="Group",
        )

    @staticmethod
    @pytest.fixture(
        scope="class",
        params=[create_bar_ptm_visualization, create_details_ptm_visualization],
        ids=["bar", "details"],
    )
    def plot_output(request, plot_kwargs, base_modification_df):
        # the step hands the calculation output to the plot method as "output_<key>"
        return request.param(**plot_kwargs, output_modification_df=base_modification_df)

    @staticmethod
    def test_table_gains_a_count_column_per_plotted_group(plot_output):
        table = plot_output["modification_df"]

        group_names = {
            match.group(1)
            for match in (
                re.fullmatch(r"(.+) \(n=\d+\)", column) for column in table.columns
            )
            if match
        }
        # The groups the plots draw for this dataset: all groups with a sample in which GFAP was
        # measured, also "fail", whose samples have no modification. AD and CTR are in the
        # metadata but have no such samples, so they appear in neither plot nor table.
        assert group_names == {"clean", "exon", "old", "fail"}

    @staticmethod
    def test_every_detected_modification_is_still_listed(
        plot_output, base_modification_df
    ):
        table = plot_output["modification_df"]

        key_columns = ["Location", "Amino Acid", "Modification", "Isoform"]
        pd.testing.assert_frame_equal(
            table[key_columns].sort_values(by=key_columns).reset_index(drop=True),
            base_modification_df[key_columns]
            .sort_values(by=key_columns)
            .reset_index(drop=True),
        )

    @staticmethod
    def test_modifications_outside_the_plot_are_marked(plot_output):
        table = plot_output["modification_df"]

        assert IN_PLOT_COLUMN in table.columns
        assert table[IN_PLOT_COLUMN].any(), "no modification was marked as plotted"

    @staticmethod
    def test_plotted_modifications_were_detected_in_at_least_one_sample(plot_output):
        # Both plots drop sites that were not detected in any sample of the shown groups, so a
        # plotted site must have a non-zero count somewhere.
        table = plot_output["modification_df"]
        group_columns = [
            column for column in table.columns if re.fullmatch(r".+ \(n=\d+\)", column)
        ]

        plotted = table[table[IN_PLOT_COLUMN]]
        assert (plotted[group_columns].sum(axis=1) > 0).all()

    @staticmethod
    def test_counts_never_exceed_the_group_size(plot_output):
        table = plot_output["modification_df"]

        for column in table.columns:
            match = re.fullmatch(r".+ \(n=(\d+)\)", column)
            if match:
                assert table[column].max() <= int(match.group(1))


class TestModificationsMissingFromTheSettings:
    """
    The plots warn that modifications missing from the settings can be found in the tables section,
    so those modifications have to stay in the table and be marked as not plotted instead.
    """

    @staticmethod
    @pytest.fixture
    def tmp_ptm_settings_dir(tmp_path_factory):
        return tmp_path_factory.mktemp("ptm_settings")

    @staticmethod
    @pytest.mark.parametrize(
        "plot_func",
        [create_bar_ptm_visualization, create_details_ptm_visualization],
        ids=["bar", "details"],
    )
    def test_modifications_outside_the_settings_are_listed_but_not_marked_as_plotted(
        plot_func, tmp_ptm_settings_dir
    ):
        reduced_settings = TEST_PTM_VISUALIZATION_PATH / "ptm_settings_fewer_ptms.yaml"

        with mock_settings_file(reduced_settings, tmp_ptm_settings_dir):
            base_kwargs = dict(
                psm_df=get_evidence_df(GFAP_EVIDENCE_FILE_PATH),
                evidence_file_q_value_threshold=Q_VALUE_THRESHOLD,
                fasta_file_path=GFAP_FASTA_FILE_PATH,
                regions_file_path=GFAP_REGIONS_FILE_PATH,
            )
            table = plot_func(
                **base_kwargs,
                metadata_df=get_metadata_df(GFAP_METADATA_FILE_PATH),
                metadata_column="Group",
                output_modification_df=get_detected_modifications(**base_kwargs)[
                    "modification_df"
                ],
            )["modification_df"]

        # the reduced settings only contain Phospho
        plotted = set(table[table[IN_PLOT_COLUMN]]["Modification"])
        not_plotted = set(table[~table[IN_PLOT_COLUMN]]["Modification"])
        assert plotted == {"Phospho"}
        assert {"Citrullination", "Acetyl", "GG"}.issubset(not_plotted)


class TestPlottingWithoutTheCalculationOutput:
    @staticmethod
    @pytest.mark.parametrize(
        "plot_func",
        [create_bar_ptm_visualization, create_details_ptm_visualization],
        ids=["bar", "details"],
    )
    def test_plot_still_works_and_reports_no_table(plot_func):
        result = plot_func(
            psm_df=get_evidence_df(GFAP_EVIDENCE_FILE_PATH),
            evidence_file_q_value_threshold=Q_VALUE_THRESHOLD,
            fasta_file_path=GFAP_FASTA_FILE_PATH,
            regions_file_path=GFAP_REGIONS_FILE_PATH,
            metadata_df=get_metadata_df(GFAP_METADATA_FILE_PATH),
            metadata_column="Group",
        )

        assert len(result["plots"]) == 1
        assert "modification_df" not in result
