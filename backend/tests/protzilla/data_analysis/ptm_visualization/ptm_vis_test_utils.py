import re
import shutil
from contextlib import contextmanager
from pathlib import Path
from typing import Optional
from unittest import mock

from protein_sequencing.regions import read_regions_csv

from backend.main.views_helper import load_settings_from_file
from backend.protzilla.constants.intensity_types import IntensityType
from backend.protzilla.constants.option_types import Separators
from backend.protzilla.constants.paths import (
    DEFAULT_PTM_SETTINGS_FILE_STEM,
    SETTINGS_PATH,
)
from backend.protzilla.data_analysis.ptm_visualization import ptm_vis_utils
from backend.protzilla.data_analysis.ptm_visualization.ptm_bar_plot import (
    create_bar_ptm_visualization,
)
from backend.protzilla.data_analysis.ptm_visualization.ptm_details_plot import (
    create_details_ptm_visualization,
)
from backend.protzilla.disk_operator import YamlOperator
from backend.protzilla.importing import peptide_import
from backend.protzilla.importing.metadata_import import metadata_import_method


def get_evidence_df(path: Path):
    outputs = peptide_import.evidence_import(
        file_path=path,
        # It's not really important for downstream tasks which intensity type we use, as long as it is in the
        # evidence df
        intensity_name=IntensityType.INTENSITY.value,
        map_to_uniprot=False,
    )
    return outputs["psm_df"]


def get_metadata_df(path: Path):
    return metadata_import_method(
        file_path=path,
        feature_orientation="columns",
        separator=Separators.comma.value,
    )["metadata_df"]


@contextmanager
def mock_settings_file(new_settings_file_path: Path, tmp_dir: Path):
    """Use the given PTM settings file instead of the custom one."""
    # Builds on the settings dir that is currently active, i.e. the isolated one set up in conftest.py, so that the
    # user's local custom settings never leak into the tests
    shutil.copytree(
        load_settings_from_file.__defaults__[1], tmp_dir, dirs_exist_ok=True
    )
    shutil.copy(new_settings_file_path, tmp_dir)
    with (
        # The values of default arguments are bound when a function is defined, so it would not be enough to
        # overwrite SETTINGS_PATH
        mock.patch.object(
            load_settings_from_file,
            "__defaults__",
            (load_settings_from_file.__defaults__[0], tmp_dir.resolve()),
        ),
        mock.patch.object(
            ptm_vis_utils,
            "CUSTOM_PTM_SETTINGS_FILE_STEM",
            new_settings_file_path.stem,
        ),
    ):
        yield


@contextmanager
def changed_ptm_settings(tmp_dir: Path, change):
    """Use the default PTM settings, modified in place by `change`."""
    settings = YamlOperator().read(
        SETTINGS_PATH / f"{DEFAULT_PTM_SETTINGS_FILE_STEM}.yaml"
    )
    change(settings)
    settings_file = tmp_dir / "ptm_settings_changed.yaml"
    YamlOperator().write(settings_file, settings)
    with mock_settings_file(settings_file, tmp_dir / "settings"):
        yield


_POINT = re.compile(r"(-?[\d.]+),(-?[\d.]+)")


def _path_points(path: str) -> list[tuple[float, float]]:
    return [(float(x), float(y)) for x, y in _POINT.findall(path)]


def validate_layout(plot):
    """Everything is inside the figure and every leader line starts on a drawn region of the sequence, i.e. not
    beyond its ends or in the gap between the variants of an alternative exon."""
    assert plot.layout.meta["fixed_layout"]
    width, height = plot.layout.width, plot.layout.height
    for annotation in plot.layout.annotations:
        assert 0 <= annotation.x <= width and 0 <= annotation.y <= height, annotation

    regions = [
        _path_points(shape.path)
        for shape in plot.layout.shapes
        if shape.name == "region"
    ]
    assert regions, "The sequence is not drawn"
    # The sequence runs along the axis in which its regions differ
    horizontal = len({point[1] for points in regions for point in points}) == 2
    along = 0 if horizontal else 1
    region_ranges = [
        (min(p[along] for p in points), max(p[along] for p in points))
        for points in regions
    ]
    for shape in plot.layout.shapes:
        if shape.name == "leader-line":
            start = _path_points(shape.path)[0][along]
            assert any(low <= start <= high for low, high in region_ranges), shape.path


def texts(plot, *names: str) -> set[str]:
    """The texts of the annotations with the given names, e.g. "ptm-label" or "group-label"."""
    return {
        annotation.text
        for annotation in plot.layout.annotations
        if annotation.name in names and annotation.text
    }


def legend_entries(plot) -> set[str]:
    """The modification types listed in the legend, which is a single text with one colored line per type."""
    return {
        entry
        for legend in texts(plot, "legend")
        for entry in re.findall(r"<span[^>]*>([^<]+)</span>", legend)
    }


def _assert_contains(shown: set[str], required, what: str):
    missing = set(required) - shown
    assert not missing, f"{what} missing from the plot: {missing}"


def validate_plot_outputs(
    plot,
    plot_func,
    all_groups: set,
    required_groups: set,
    validation_config: Optional["PlotValidationConfig"],
    regions_file_path: Path,
):
    validate_layout(plot)
    _assert_contains(
        legend_entries(plot), validation_config.required_ptm_types, "PTM types"
    )
    _assert_contains(texts(plot, "ptm-label"), validation_config.required_ptms, "PTMs")

    # Regions are labelled on the sequence, in the details plot also next to the heatmaps, with their name or, if
    # that does not fit, their short name
    region_labels = texts(plot, "region-label", "block-label")
    _assert_contains(region_labels, validation_config.required_region_names, "Regions")
    regions = read_regions_csv(regions_file_path)
    names = {region.name for region in regions} | {
        region.short_name for region in regions
    }
    assert region_labels <= names, region_labels - names

    if plot_func in (create_details_ptm_visualization, create_bar_ptm_visualization):
        assert texts(plot, "group-label") == set(required_groups)
        assert set(required_groups) <= all_groups

    if plot_func == create_details_ptm_visualization:
        _assert_contains(
            texts(plot, "cleavage-label"),
            validation_config.required_cleavages,
            "Cleavages",
        )

    all_texts = {annotation.text for annotation in plot.layout.annotations}
    assert not set(validation_config.excluded_strings) & all_texts


def run_plot_and_validate(plot_func, kwargs, validation_config, required_groups):
    result = plot_func(**kwargs)
    assert len(result["plots"]) == 1
    plot = result["plots"][0]

    validate_plot_outputs(
        plot,
        plot_func,
        all_groups=(
            set(kwargs["metadata_df"][kwargs["metadata_column"]].astype(str))
            if "metadata_df" in kwargs
            else set()
        ),
        required_groups=required_groups,
        validation_config=validation_config,
        regions_file_path=kwargs["regions_file_path"],
    )
    return result


def read_fasta_sequences(fasta_file_path: Path) -> list[str]:
    """Reads the plain sequences of all records of a fasta file, one string per record."""
    sequences = []
    for line in Path(fasta_file_path).read_text().splitlines():
        if line.startswith(">"):
            sequences.append("")
        elif line.strip():
            sequences[-1] += line.strip()
    return sequences
