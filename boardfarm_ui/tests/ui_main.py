"""NiceGUI main file for the ``user`` fixture (``main_file`` ini option)."""

import os

from nicegui import ui

from boardfarm_ui.cli import create

create(["--results-dir", os.environ["BOARDFARM_UI_TEST_RESULTS"]])
ui.run()
