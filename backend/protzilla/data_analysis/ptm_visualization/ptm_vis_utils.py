"""Glue between PROTzilla and the protein_sequencing package: settings, inputs, tables and messages."""

import itertools
import logging
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

import pandas as pd
import plotly.graph_objects as go
from protein_sequencing.plotting.canvas import PlotTooSmallError
from protein_sequencing.plotting.common import PlotResult
from protein_sequencing.plotting.style import (
    GroupStyle,
    ModificationStyle,
    Orientation,
    PlotStyle,
    Side,
)
from protein_sequencing.preprocessing import PreprocessingResult, preprocess_max_quant
from protein_sequencing.protein import Protein
from protein_sequencing.regions import RegionSpan, read_regions_csv, region_spans

from backend.main.views_helper import load_settings_from_file
from backend.protzilla.constants.colors import PLOT_COLOR_SEQUENCE
from backend.protzilla.constants.paths import (
    CUSTOM_PLOT_SETTINGS_FILE_STEM,
    CUSTOM_PTM_SETTINGS_FILE_STEM,
    DEFAULT_PLOT_SETTINGS_FILE_STEM,
    DEFAULT_PTM_SETTINGS_FILE_STEM,
)

# The PTM plots lay out text and shapes in the pixels of the canvas, so the canvas has to be sized in the unit Plotly
# lays out in: CSS pixels at 96 dpi. The export resolution is applied uniformly at download time through Plotly's
# `scale` argument instead.
SCREEN_DPI = 96
POINTS_PER_INCH = 72
MM_PER_INCH = 25.4


def convert_settings_mm_size_to_px(size: float) -> float:
    return size / MM_PER_INCH * SCREEN_DPI


def convert_settings_pt_size_to_px(size: float) -> int:
    return round(size * SCREEN_DPI / POINTS_PER_INCH)


# Settings


# Plot settings that take precedence over the saved plot settings while a PTM plot is rendered, see
# override_plot_settings.
_plot_settings_override: ContextVar[dict | None] = ContextVar(
    "ptm_plot_settings_override", default=None
)


@contextmanager
def override_plot_settings(plot_settings: dict) -> Iterator[None]:
    """Render PTM plots with the given plot settings instead of the saved ones.

    The size and text size of a PTM plot are fixed when it is created (see mark_as_fixed_layout), so a different
    export size can only be achieved by rendering the figure again. Only the keys that are passed are overridden
    (e.g. width, height, text_size, font, custom_font).
    """
    token = _plot_settings_override.set(dict(plot_settings))
    try:
        yield
    finally:
        _plot_settings_override.reset(token)


def load_plot_settings() -> dict:
    return {
        **load_settings_from_file(
            file_stem=CUSTOM_PLOT_SETTINGS_FILE_STEM,
            default_file_stem=DEFAULT_PLOT_SETTINGS_FILE_STEM,
        ),
        **(_plot_settings_override.get() or {}),
    }


def load_ptm_settings() -> dict:
    return load_settings_from_file(
        file_stem=CUSTOM_PTM_SETTINGS_FILE_STEM,
        default_file_stem=DEFAULT_PTM_SETTINGS_FILE_STEM,
    )


def get_plot_style(ptm_settings: dict) -> PlotStyle:
    """The style of all PTM plots, from the plot settings (size, font) and the PTM settings (modifications, colors,
    orientation). The figure is `width` long along the sequence and `height` deep across it, so a vertical plot is
    `height` wide and `width` high."""
    plot_settings = load_plot_settings()
    other_settings = ptm_settings["other_settings"]
    return PlotStyle(
        modifications={
            modification: ModificationStyle(
                name=settings["name"],
                color=settings["color"],
                amino_acids=tuple(settings["sites"]),
                side=Side[settings["above_below"]],
            )
            for modification, settings in ptm_settings["modifications"].items()
        },
        length=convert_settings_mm_size_to_px(plot_settings["width"]),
        depth=convert_settings_mm_size_to_px(plot_settings["height"]),
        orientation=(
            Orientation.VERTICAL
            if other_settings["vertical_orientation"]
            else Orientation.HORIZONTAL
        ),
        font_family=plot_settings["custom_font"] or plot_settings["font"],
        font_size=convert_settings_pt_size_to_px(plot_settings["text_size"]),
        region_colors=ptm_settings["color_settings"]["sequence_region_colors"],
    )


def get_group_styles(groups: list[str], ptm_settings: dict) -> tuple[GroupStyle, ...]:
    """The rows of the details plot: the colors of the settings, and PROTzilla's color sequence for the groups the
    settings have no color for."""
    configured = ptm_settings["color_settings"].get("group_label_colors") or {}
    fallback_colors = itertools.cycle(PLOT_COLOR_SEQUENCE)
    return tuple(
        GroupStyle(
            group,
            (group,),
            configured[group] if group in configured else next(fallback_colors),
        )
        for group in groups
    )


# Inputs


@dataclass(frozen=True)
class PTMData:
    """Everything a PTM plot is created from."""

    protein: Protein
    spans: list[RegionSpan]
    result: PreprocessingResult


def prepare_data(
    psm_df: pd.DataFrame,
    evidence_file_q_value_threshold: float,
    fasta_file_path: Path,
    regions_file_path: Path,
    metadata_df: pd.DataFrame | None = None,
    metadata_column: str | None = None,
) -> PTMData:
    protein = Protein.from_fasta(fasta_file_path)
    spans = region_spans(read_regions_csv(regions_file_path), protein)
    result = preprocess_max_quant(
        psm_df,
        protein,
        pep_threshold=evidence_file_q_value_threshold,
        metadata_df=metadata_df,
        metadata_column=metadata_column,
    )
    return PTMData(protein, spans, result)


def groups_in_metadata_order(
    metadata_df: pd.DataFrame, metadata_column: str, result: PreprocessingResult
) -> list[str]:
    """The groups that have samples in the result, in the order they first appear in the metadata. Groups without
    samples in which the protein was measured are left out."""
    measured = set(result.groups)
    return [
        group
        for group in dict.fromkeys(metadata_df[metadata_column].astype(str))
        if group in measured
    ]


# Outputs

IN_PLOT_COLUMN = "In Plot"
MODIFICATION_TABLE_COLUMNS = ("Location", "Amino Acid", "Modification", "Isoform")


def group_count_column_name(group: str, group_size: int) -> str:
    # The group size is part of the name, so that the fraction the plots draw (count / group size) can be read off
    return f"{group} (n={group_size})"


def get_modification_table(result: PreprocessingResult) -> pd.DataFrame:
    """One row per detected modification site. The location is the position in the sequence the isoform column
    refers to, which is also what the plots label the site with."""
    return pd.DataFrame(
        [
            (
                site.position.position,
                site.amino_acid,
                site.modification,
                site.position.segment.value,
            )
            for site in result.modification_sites
        ],
        columns=MODIFICATION_TABLE_COLUMNS,
    )


def get_modification_table_with_group_counts(
    result: PreprocessingResult, plot_result: PlotResult
) -> pd.DataFrame:
    """The modification table with whether the plot shows a site and, per shown group, in how many of its samples
    the site was detected."""
    table = get_modification_table(result)
    plotted = set(plot_result.plotted_sites)
    table[IN_PLOT_COLUMN] = [site in plotted for site in result.modification_sites]
    detected = result.modifications.astype(int)
    for group in plot_result.shown_groups:
        in_group = result.sample_groups == group
        column = group_count_column_name(group, int(in_group.sum()))
        table[column] = detected[in_group].sum().to_numpy(dtype=int)
    return table


def to_messages(warnings: list[str]) -> list[dict]:
    return [dict(level=logging.WARNING, msg=warning) for warning in warnings]


def mark_as_fixed_layout(fig: go.Figure) -> go.Figure:
    """Tag a figure whose geometry only holds at its own canvas size.

    The PTM plots position and size shapes and text in the pixels of ``layout.width``/``layout.height``. Rescaling
    such a figure in the browser moves the shapes but not the text, which makes labels overlap, so the plot download
    has to leave width, height and margins untouched. The flag is how the frontend recognises those figures.
    """
    meta = fig.layout.meta if isinstance(fig.layout.meta, dict) else {}
    fig.update_layout(meta={**meta, "fixed_layout": True})
    return fig


@contextmanager
def explain_plot_size_errors() -> Iterator[None]:
    """Tell the user how to fix a plot whose content does not fit its size.

    Whether a plot fits depends on the width, height and text size in the plot settings and on the number of sites
    and groups.
    """
    try:
        yield
    except PlotTooSmallError as e:
        raise ValueError(
            f"The plot is too small to show all of its content ({e}) Increase the width and/or height, or decrease "
            f"the text size in the plot settings."
        ) from e
