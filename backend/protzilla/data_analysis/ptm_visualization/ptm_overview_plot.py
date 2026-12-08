from pathlib import Path

import pandas as pd
from protein_sequencing.plotting.overview import create_overview_plot

from backend.protzilla.data_analysis.ptm_visualization.ptm_vis_utils import (
    explain_plot_size_errors,
    get_modification_table,
    get_plot_style,
    load_ptm_settings,
    mark_as_fixed_layout,
    prepare_data,
    to_messages,
)


def get_detected_modifications(
    psm_df: pd.DataFrame,
    evidence_file_q_value_threshold: float,
    fasta_file_path: Path,
    regions_file_path: Path,
) -> dict:
    data = prepare_data(
        psm_df, evidence_file_q_value_threshold, fasta_file_path, regions_file_path
    )
    return dict(modification_df=get_modification_table(data.result))


# --8<-- [start:create_overview_ptm_visualization]
def create_overview_ptm_visualization(
    psm_df: pd.DataFrame,
    evidence_file_q_value_threshold: float,
    fasta_file_path: Path,
    regions_file_path: Path,
) -> dict:
    data = prepare_data(
        psm_df, evidence_file_q_value_threshold, fasta_file_path, regions_file_path
    )
    style = get_plot_style(load_ptm_settings())
    with explain_plot_size_errors():
        plot = create_overview_plot(data.protein, data.spans, data.result, style)
    return dict(
        plots=[mark_as_fixed_layout(plot.figure)], messages=to_messages(plot.warnings)
    )


# --8<-- [end:create_overview_ptm_visualization]
