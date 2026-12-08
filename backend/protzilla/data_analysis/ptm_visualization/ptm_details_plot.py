from pathlib import Path

import pandas as pd
from protein_sequencing.plotting.details import create_details_plot
from protein_sequencing.plotting.style import ColorScale, DetailsConfig

from backend.protzilla.data_analysis.ptm_visualization.ptm_vis_utils import (
    explain_plot_size_errors,
    get_group_styles,
    get_modification_table_with_group_counts,
    get_plot_style,
    groups_in_metadata_order,
    load_ptm_settings,
    mark_as_fixed_layout,
    prepare_data,
    to_messages,
)


def get_details_config(groups: list[str], ptm_settings: dict) -> DetailsConfig:
    colors = ptm_settings["color_settings"]
    return DetailsConfig(
        groups=get_group_styles(groups, ptm_settings),
        ptm_scale=ColorScale(
            colors["ptm_scale_color_low"],
            colors["ptm_scale_color_mid"],
            colors["ptm_scale_color_high"],
        ),
        cleavage_scale=ColorScale(
            colors["cleavage_scale_color_low"],
            colors["cleavage_scale_color_mid"],
            colors["cleavage_scale_color_high"],
        ),
        cleavage_label_color=colors["cleavage_label_color"],
        region_label_angle=ptm_settings["other_settings"]["label_angle"],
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
    """Heatmaps of the frequency of modification sites (above the sequence) and cleavage sites (below it) per group.

    If the calculation produced a modification table (`output_modification_df`), it is replaced by one that also
    says which sites the plot shows and in how many samples of each shown group they were detected.
    """
    data = prepare_data(
        psm_df,
        evidence_file_q_value_threshold,
        fasta_file_path,
        regions_file_path,
        metadata_df,
        metadata_column,
    )
    ptm_settings = load_ptm_settings()
    config = get_details_config(
        groups_in_metadata_order(metadata_df, metadata_column, data.result),
        ptm_settings,
    )
    style = get_plot_style(ptm_settings)
    with explain_plot_size_errors():
        plot = create_details_plot(data.protein, data.spans, data.result, style, config)

    outputs = dict(
        plots=[mark_as_fixed_layout(plot.figure)], messages=to_messages(plot.warnings)
    )
    if output_modification_df is not None:
        outputs["modification_df"] = get_modification_table_with_group_counts(
            data.result, plot
        )
    return outputs


# --8<-- [end:create_details_ptm_visualization]
