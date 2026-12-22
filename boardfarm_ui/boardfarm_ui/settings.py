"""In-memory session settings, filled from the config file at launch.

Nothing here is saved: a session's changes last until the UI exits. Use
"Save as config file…" (Settings page) to keep a setup.
"""

from __future__ import annotations

from dataclasses import dataclass, field

THEMES: tuple[str, ...] = ("classic", "blueprint", "evergreen")


@dataclass
class Settings:
    """Session settings the pages read and change."""

    theme: str = "classic"
    results_dir: str = ""
    test_dir: str = ""
    last_board: str = ""
    last_env: str = ""
    plugin_args: dict[str, str] = field(default_factory=dict)
    collapsed: set[str] = field(default_factory=set)  # collapsed page sections, by key
