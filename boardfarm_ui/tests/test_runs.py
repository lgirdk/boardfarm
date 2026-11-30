import os
from datetime import datetime

import pytest

from boardfarm_ui.runs import (
    RunRecord,
    delete_run,
    junit_cases,
    list_runs,
    new_run_dir,
    read_record,
    shown_outcome,
    test_states,
    write_record,
)


def test_new_run_dir_name_and_collision(tmp_path):
    t = datetime(2026, 11, 30, 10, 5, 9)
    a = new_run_dir(tmp_path, "lab/board 1", t)
    b = new_run_dir(tmp_path, "lab/board 1", t)
    assert a.name == "20261130-100509-lab_board_1" and b.name.endswith("-2") and a.is_dir()


def test_record_round_trip_and_listing_order(tmp_path):
    for i, ts in enumerate([100.0, 300.0, 200.0]):
        d = tmp_path / f"r{i}"
        d.mkdir()
        write_record(d, RunRecord(run_id=d.name, runner="pytest", board="b", env_path="e",
                                  inventory_paths=[], test_dir="t", selected=[], started_at=ts))
    assert [r.started_at for _, r in list_runs(tmp_path)] == [300.0, 200.0, 100.0]
    assert read_record(tmp_path / "r0").run_id == "r0"


def test_list_runs_skips_corrupt(tmp_path):
    (tmp_path / "bad").mkdir()
    (tmp_path / "bad" / "run.json").write_text("{")
    (tmp_path / "empty").mkdir()
    assert list_runs(tmp_path) == [] and list_runs(tmp_path / "missing") == []


@pytest.mark.parametrize("text", ["[]", "null", '"x"', "1"])
def test_list_runs_skips_non_object_json(tmp_path, text):
    (tmp_path / "odd").mkdir()
    (tmp_path / "odd" / "run.json").write_text(text)
    assert read_record(tmp_path / "odd") is None and list_runs(tmp_path) == []


def test_delete_run_refuses_traversal(tmp_path):
    with pytest.raises(ValueError):
        delete_run(tmp_path, "../etc")


def test_delete_run_removes_dir(tmp_path):
    (tmp_path / "r").mkdir()
    delete_run(tmp_path, "r")
    assert not (tmp_path / "r").exists()


def test_test_states(tmp_path):
    p = tmp_path / "progress.jsonl"
    p.write_text("\n".join([
        '{"event":"start","nodeid":"a.py::t1"}',
        '{"event":"report","nodeid":"a.py::t1","when":"call","outcome":"passed"}',
        '{"event":"start","nodeid":"a.py::t2"}',
        '{"event":"report","nodeid":"a.py::t2","when":"setup","outcome":"failed"}',
        'garbage',
        '{"event":"start","nodeid":"a.py::t3"}',
        '{"event":"report","nodeid":"a.py::t3","when":"setup","outcome":"skipped"}',
        '{"event":"start","nodeid":"a.py::t4"}']))
    assert test_states(p) == {"a.py::t1": "passed", "a.py::t2": "error",
                              "a.py::t3": "skipped", "a.py::t4": "running"}


def test_junit_cases(tmp_path):
    p = tmp_path / "junit.xml"
    p.write_text('<testsuites><testsuite><testcase classname="tests.test_a" name="t1" time="0.5"/>'
                 '<testcase classname="tests.test_a" name="t2" time="1"><failure message="boom"/></testcase>'
                 '</testsuite></testsuites>')
    cases = junit_cases(p)
    assert [(c.name, c.outcome) for c in cases] == [("t1", "passed"), ("t2", "failed")]
    assert cases[1].message == "boom" and junit_cases(tmp_path / "none.xml") == []


def test_list_runs_tolerates_unsortable_started_at(tmp_path):
    good = tmp_path / "good"
    good.mkdir()
    write_record(good, RunRecord(run_id="good", runner="pytest", board="b", env_path="e",
                                 inventory_paths=[], test_dir="t", selected=[], started_at=5.0))
    for name, value in (("oops", '"oops"'), ("none", "null"), ("lst", "[1]")):
        d = tmp_path / name
        d.mkdir()
        (d / "run.json").write_text(
            '{"run_id": "%s", "runner": "p", "board": "b", "env_path": "e", '
            '"inventory_paths": [], "test_dir": "t", "selected": [], "started_at": %s}' % (name, value))
    runs = list_runs(tmp_path)
    assert runs[0][0].name == "good"
    assert {p.name for p, _ in runs} == {"good", "oops", "none", "lst"}


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
def test_delete_run_raises_when_it_cannot_delete(tmp_path):
    d = tmp_path / "r"
    (d / "sub").mkdir(parents=True)
    (d / "sub" / "f").write_text("x")
    os.chmod(d / "sub", 0o500)
    try:
        with pytest.raises(OSError):
            delete_run(tmp_path, "r")
        assert d.exists()
    finally:
        os.chmod(d / "sub", 0o700)


def test_delete_run_missing_dir_is_ok(tmp_path):
    delete_run(tmp_path, "gone")


def test_shown_outcome():
    assert shown_outcome("passed", running=False) == "passed"
    assert shown_outcome(None, running=True) == "running"
    assert shown_outcome(None, running=False) == "interrupted"
