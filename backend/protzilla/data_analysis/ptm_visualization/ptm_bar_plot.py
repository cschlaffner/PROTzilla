from pathlib import Path

import pandas as pd
from protein_sequencing.plotting.bar import create_bar_plot
from protein_sequencing.plotting.style import BarConfig

from backend.protzilla.data_analysis.ptm_visualization.ptm_vis_utils import (
    explain_plot_size_errors,
    get_group_coloring,
    get_modification_table_with_group_counts,
    get_plot_style,
    load_ptm_settings,
    mark_as_fixed_layout,
    prepare_data,
    to_messages,
)


# --8<-- [start:create_bar_ptm_visualization]
def create_bar_ptm_visualization(
    psm_df: pd.DataFrame,
    evidence_file_q_value_threshold: float,
    fasta_file_path: Path,
    regions_file_path: Path,
    metadata_df: pd.DataFrame,
    metadata_column: str,
    color_column: str | None = None,
    output_modification_df: pd.DataFrame | None = None,
) -> dict:
    """Bar plot of the fraction of samples per group in which each modification site was detected.

    With a `color_column`, the names and bars of the groups are colored by the value the metadata gives them in that
    column (e.g. cell lines by subtype), and groups with the same value are shown next to each other.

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
    coloring = get_group_coloring(
        metadata_df, metadata_column, color_column, data.result, ptm_settings
    )
    config = BarConfig(
        groups=tuple(coloring.groups),
        group_colors=coloring.colors or {},
        group_legend=coloring.legend,
    )
    style = get_plot_style(ptm_settings)
    with explain_plot_size_errors():
        plot = create_bar_plot(data.protein, data.spans, data.result, style, config)

    outputs = dict(
        plots=[mark_as_fixed_layout(plot.figure)],
        messages=to_messages([*coloring.warnings, *plot.warnings]),
    )
    if output_modification_df is not None:
        outputs["modification_df"] = get_modification_table_with_group_counts(
            data.result, plot
        )
    return outputs


# --8<-- [end:create_bar_ptm_visualization]
