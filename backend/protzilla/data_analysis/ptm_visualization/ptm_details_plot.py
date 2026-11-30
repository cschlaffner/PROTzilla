import itertools
import types
from pathlib import Path

import pandas as pd
from protein_sequencing.details_plot import DetailsPlotter

from backend.main.views_helper import load_settings_from_file
from backend.protzilla.constants.colors import PLOT_COLOR_SEQUENCE
from backend.protzilla.constants.paths import (
    CUSTOM_PTM_SETTINGS_FILE_STEM,
    DEFAULT_PTM_SETTINGS_FILE_STEM,
)
from backend.protzilla.data_analysis.ptm_visualization.ptm_overview_plot import (
    get_modification_table,
)
from backend.protzilla.data_analysis.ptm_visualization.ptm_vis_utils import (
    add_group_counts_to_modifications,
    get_group_dict_from_df,
    get_plotted_sites_from_columns,
    explain_plot_size_errors,
    mark_as_fixed_layout,
    preprocess_files,
    preserve_modification_file,
)


def _has_cleavages(cleavage_file: Path) -> bool:
    """Whether the preprocessor found any cleavage at all.

    Ensures ideal usage of the plot space by not keeping empty whitespace in one half of the plot.
    """
    with open(cleavage_file, "r") as f:
        header = f.readline().strip().split(",")
    return len([column for column in header if column not in ("ID", "Group")]) > 0


def get_details_plot_config_module(
    metadata_df: pd.DataFrame, metadata_col: str, out_dir: Path
) -> types.ModuleType:
    modification_file = out_dir / "result_max_quant_mods.csv"
    cleavage_file = out_dir / "result_max_quant_cleavages.csv"

    settings = load_settings_from_file(
        file_stem=CUSTOM_PTM_SETTINGS_FILE_STEM,
        default_file_stem=DEFAULT_PTM_SETTINGS_FILE_STEM,
    )
    color_settings = settings["color_settings"]

    groups = get_group_dict_from_df(metadata_df, metadata_col)
    try:
        missing_groups = set(groups.keys()) - set(
            color_settings["group_label_colors"].keys()
        )
        given_color_dict = {
            k: ([v], color_settings["group_label_colors"][k])
            for k, v in groups.items()
            if k not in missing_groups
        }
        fallback_dict = {k: v for k, v in groups.items() if k in missing_groups}
        fallback_color_dict = {
            k: ([v], color)
            for (k, v), color in zip(
                fallback_dict.items(), itertools.cycle(PLOT_COLOR_SEQUENCE)
            )
        }
        details_groups = {**given_color_dict, **fallback_color_dict}
    except:
        raise ValueError(
            "Not all groups in the provided groups file have a corresponding label colour defined in the settings. "
            "Couldn't use default colour cycle as fallback. Please provide colors for all group labels in the "
            "'PTM Visualization' settings.."
        )

    if len(details_groups) == 0:
        raise ValueError(
            "No groups found in the provided groups file for details plot visualization."
        )

    plot_config_module = types.ModuleType("plot_config")
    plot_config_module.__dict__.update(
        {
            # Details plot settings
            "MODIFICATION_THRESHOLD": 1,
            "INPUT_FILES": {
                **(
                    {"B": ("Cleavage", cleavage_file)}
                    if _has_cleavages(cleavage_file)
                    else {}
                ),
                "A": ("PTM", modification_file),
            },
            "CLEAVAGES_TO_HIGHLIGHT": [],
            "CLEAVAGE_HIGHLIGHT_COLOR": "#ff0000",
            "CLEAVAGE_LABEL_COLOR": color_settings["cleavage_label_color"],
            "CLEAVAGE_SCALE_COLOR_LOW": color_settings["cleavage_scale_color_low"],
            "CLEAVAGE_SCALE_COLOR_MID": color_settings["cleavage_scale_color_mid"],
            "CLEAVAGE_SCALE_COLOR_HIGH": color_settings["cleavage_scale_color_high"],
            "CLEAVAGE_LEGEND_TITLE": "Proteolytic<br>Cleavage<br>Frequency",
            "PTM_SCALE_COLOR_LOW": color_settings["ptm_scale_color_low"],
            "PTM_SCALE_COLOR_MID": color_settings["ptm_scale_color_mid"],
            "PTM_SCALE_COLOR_HIGH": color_settings["ptm_scale_color_high"],
            "PTM_LEGEND_TITLE": "PTM <br>Frequency",
            "GROUPS": details_groups,
            "PTM_RECT_LENGTH": 25,
            "REGION_LABEL_ANGLE_GROUPS": settings["other_settings"]["label_angle"],
            "SHOW_PLOT": False,
            "SAVE_PLOT": False,
        }
    )
    return plot_config_module


def _get_modification_table_with_group_counts(
    config_module: types.ModuleType,
    out_dir: Path,
    fasta_file_path: Path,
    modification_file: Path,
    plotter: DetailsPlotter,
    plot_config_module: types.ModuleType,
) -> pd.DataFrame:
    # Re-running the filter is cheap (it only reads the modification file) and guarantees that the
    # table reports exactly the sites the details plot just drew.
    filtered_df = plotter.filter_relevant_modification_sites(
        modification_file, plot_config_module.MODIFICATION_THRESHOLD
    )

    modification_df = get_modification_table(
        config_module=config_module,
        out_dir=out_dir,
        fasta_file_path=fasta_file_path,
        mod_file=modification_file,
        include_label=True,
    )
    return add_group_counts_to_modifications(
        modification_df,
        modification_file,
        # create_details_plot drops the groups that have no data from the config
        groups=list(plot_config_module.GROUPS),
        plotted_sites=get_plotted_sites_from_columns(filtered_df),
    )


# --8<-- [start:create_details_ptm_visualization]
def create_details_ptm_visualization(
    psm_df: pd.DataFrame,
    evidence_file_q_value_threshold: float,
    fasta_file_path: Path,
    regions_file_path: Path,
    metadata_df: pd.DataFrame,
    metadata_column: str,
    output_modification_df: pd.DataFrame | None = None,
) -> dict:
    config_module, out_dir = preprocess_files(
        psm_df=psm_df,
        evidence_file_q_value_threshold=evidence_file_q_value_threshold,
        fasta_file_path=fasta_file_path,
        regions_file_path=regions_file_path,
        metadata_df=metadata_df,
        metadata_column=metadata_column,
    )

    plot_config_module = get_details_plot_config_module(
        metadata_df, metadata_column, out_dir
    )
    plotter = DetailsPlotter(
        config=config_module,
        plot_config=plot_config_module,
        input_file=str(fasta_file_path),
        output_path=str(out_dir),
    )
    ptm_input_file = next(
        input_file
        for input_type, input_file in plot_config_module.INPUT_FILES.values()
        if input_type == "PTM"
    )
    with preserve_modification_file(ptm_input_file) as modification_file:
        with explain_plot_size_errors():
            fig, messages = plotter.create_details_plot()

        outputs = dict(plots=[mark_as_fixed_layout(fig)], messages=messages)
        if output_modification_df is not None:
            outputs["modification_df"] = _get_modification_table_with_group_counts(
                config_module=config_module,
                out_dir=out_dir,
                fasta_file_path=fasta_file_path,
                modification_file=modification_file,
                plotter=plotter,
                plot_config_module=plot_config_module,
            )
    return outputs


# --8<-- [end:create_details_ptm_visualization]
