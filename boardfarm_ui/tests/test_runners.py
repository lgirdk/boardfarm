import pytest

from boardfarm_ui.runners import default_runners
from boardfarm_ui.runners.base import CollectError, RunSpec
from boardfarm_ui.runners.pytest_runner import PytestRunner


def test_collect_real_suite(tmp_path):
    (tmp_path / "test_a.py").write_text("def test_one(): pass\ndef test_two(): pass\n")
    items = PytestRunner().collect(tmp_path)
    assert [i.nodeid for i in items] == ["test_a.py::test_one", "test_a.py::test_two"]
    assert items[0].file == "test_a.py"


def test_collect_empty_dir_returns_empty(tmp_path):
    assert PytestRunner().collect(tmp_path) == []


def test_collect_syntax_error_raises(tmp_path):
    (tmp_path / "test_bad.py").write_text("def (:\n")
    with pytest.raises(CollectError):
        PytestRunner().collect(tmp_path)


def test_build_argv_and_env(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTEST_ADDOPTS", "-x")
    spec = RunSpec(
        board="b1",
        inventory_file=tmp_path / "i.json",
        env_file=tmp_path / "e.json",
        test_dir=tmp_path / "suite",
        selected=["test_a.py::test_one"],
        test_names="MVX_TST-1",
        extra_args=["-v"],
        skip_boot=True,
    )
    argv, env = PytestRunner().build(spec, tmp_path / "run")
    assert argv[1:7] == [
        "-m", "pytest", "-p", "no:cacheprovider", "-p", "pytest_boardfarm3.api.progress",
    ]
    assert "--board-name=b1" in argv
    assert "--skip-boot" in argv
    assert "--self-contained-html" in argv
    assert f"--rootdir={tmp_path / 'suite'}" in argv
    assert argv[-3:] == ["-v", "--test-names=MVX_TST-1", "test_a.py::test_one"]
    assert "PYTEST_ADDOPTS" not in env
    assert env["PYTHONUNBUFFERED"] == "1"
    assert env["BOARDFARM_RUN_PROGRESS"] == str(tmp_path / "run" / "progress.jsonl")


def test_robot_unavailable():
    r = default_runners()["robot"]
    assert "not available yet" in r.availability()


def test_collect_ids_are_relative_to_the_suite(tmp_path):
    (tmp_path / "pytest.ini").write_text("[pytest]\n")  # an ini above the suite
    suite = tmp_path / "suite"
    suite.mkdir()
    (suite / "test_a.py").write_text("def test_one(): pass\n")
    items = PytestRunner().collect(suite)
    assert [i.nodeid for i in items] == ["test_a.py::test_one"]


def test_collect_ignores_pytest_addopts(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTEST_ADDOPTS", "--no-such-option")
    monkeypatch.setenv("PYTEST_PLUGINS", "no_such_plugin_module")
    (tmp_path / "test_a.py").write_text("def test_one(): pass\n")
    assert [i.nodeid for i in PytestRunner().collect(tmp_path)] == ["test_a.py::test_one"]


def test_build_skip_contingency_checks(tmp_path):
    base = dict(board="b1", inventory_file=tmp_path / "i.json", env_file=tmp_path / "e.json",
                test_dir=tmp_path, selected=[])
    argv, _ = PytestRunner().build(RunSpec(**base, skip_contingency_checks=True), tmp_path / "r")
    assert "--skip-contingency-checks" in argv
    argv, _ = PytestRunner().build(RunSpec(**base), tmp_path / "r")
    assert "--skip-contingency-checks" not in argv
