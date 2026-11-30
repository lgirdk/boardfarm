"""Test runners."""

from boardfarm_ui.runners.base import TestRunner
from boardfarm_ui.runners.pytest_runner import PytestRunner
from boardfarm_ui.runners.robot_runner import RobotRunner


def default_runners() -> dict[str, TestRunner]:
    """Return the available runners keyed by name."""
    return {"pytest": PytestRunner(), "robot": RobotRunner()}
