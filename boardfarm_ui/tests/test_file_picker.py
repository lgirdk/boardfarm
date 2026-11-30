"""LocalFilePicker directory listing."""

import os
from pathlib import Path

import pytest

from boardfarm_ui.widgets.file_picker import list_entries


def _tree(tmp_path):
    (tmp_path / "b_dir").mkdir()
    (tmp_path / "A_dir").mkdir()
    (tmp_path / ".hidden").mkdir()
    (tmp_path / "z.json").write_text("{}")
    (tmp_path / "a.json").write_text("{}")
    (tmp_path / "notes.txt").write_text("")
    return tmp_path


def test_order_and_filter(tmp_path):
    rows = list_entries(_tree(tmp_path))
    assert [r[0] for r in rows] == ["..", "A_dir/", "b_dir/", "a.json", "z.json"]
    assert rows[0][1] == tmp_path.parent


def test_pick_dir_lists_only_dirs(tmp_path):
    rows = list_entries(_tree(tmp_path), pick_dir=True)
    assert [r[0] for r in rows] == ["..", "A_dir/", "b_dir/"]


def test_suffix(tmp_path):
    rows = list_entries(_tree(tmp_path), suffix=".txt")
    assert [r[0] for r in rows][-1] == "notes.txt"


def test_root_has_no_parent_row():
    assert list_entries(Path("/"))[0][0] != ".."


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores permissions")
def test_unreadable_dir_is_empty(tmp_path):
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0)
    try:
        assert [r[0] for r in list_entries(locked)] == [".."]
    finally:
        locked.chmod(0o700)
