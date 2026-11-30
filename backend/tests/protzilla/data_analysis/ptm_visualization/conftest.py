from unittest import mock

import pytest

from backend.main.views_helper import load_settings_from_file
from backend.protzilla.constants.paths import (
    CUSTOM_PLOT_SETTINGS_FILE_STEM,
    DEFAULT_PLOT_SETTINGS_FILE_STEM,
    SETTINGS_PATH,
)
from backend.protzilla.disk_operator import YamlOperator

# The PTM plots lay out bars and labels in pixels derived from the plot settings, so whether a plot fits depends on the
# canvas size. Pin it here, so that the tests neither depend on the shipped defaults nor on the plots.yaml of whoever
# runs them.
TEST_PLOT_SETTINGS = {"width": 300, "height": 150, "text_size": 9}


@pytest.fixture(scope="package", autouse=True)
def isolated_plot_settings(tmp_path_factory):
    """Point load_settings_from_file at a settings dir that only holds the pinned plot settings.

    Custom settings that are missing there (e.g. ptm_settings.yaml) fall back to the *_default.yaml files in
    SETTINGS_PATH, which are part of the repository. Package-scoped, so that the class-scoped fixtures that already
    render plots also use it.
    """
    settings_dir = tmp_path_factory.mktemp("settings")
    op = YamlOperator()
    plot_settings = op.read(SETTINGS_PATH / f"{DEFAULT_PLOT_SETTINGS_FILE_STEM}.yaml")
    op.write(
        settings_dir / f"{CUSTOM_PLOT_SETTINGS_FILE_STEM}.yaml",
        {**plot_settings, **TEST_PLOT_SETTINGS},
    )

    # The default argument value is bound at definition time, so patching SETTINGS_PATH would not be enough
    with mock.patch.object(
        load_settings_from_file,
        "__defaults__",
        (load_settings_from_file.__defaults__[0], settings_dir.resolve()),
    ):
        yield settings_dir
