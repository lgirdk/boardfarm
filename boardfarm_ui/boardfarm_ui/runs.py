"""Run records on disk, and parsing of a run's progress and junit files."""

from __future__ import annotations

import json
import os
import re
import shutil
import xml.etree.ElementTree as ET  # noqa: S405
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime
from pathlib import Path

_RECORD_FILE = "run.json"


def _zero_counts() -> dict[str, int]:
    return {"passed": 0, "failed": 0, "error": 0, "skipped": 0}


@dataclass
class RunRecord:
    """Everything the UI remembers about one test run."""

    run_id: str
    runner: str
    board: str
    env_path: str
    inventory_paths: list[str]
    test_dir: str
    selected: list[str]
    test_names: str = ""
    extra_args: list[str] = field(default_factory=list)
    skip_boot: bool = False
    skip_contingency_checks: bool = False
    started_at: float = 0.0
    finished_at: float | None = None
    exit_code: int | None = None
    outcome: str | None = None
    cancelled: bool = False
    counts: dict[str, int] = field(default_factory=_zero_counts)


@dataclass
class CaseResult:
    """One test case from a junit report."""

    classname: str
    name: str
    outcome: str
    duration: float
    message: str


def new_run_dir(results_dir: Path, board: str, now: datetime | None = None) -> Path:
    """Create ``<YYYYMMDD-HHMMSS>-<board>`` under ``results_dir``.

    :param results_dir: parent of all run directories
    :param board: board name; unsafe characters become ``_``
    :param now: timestamp to use, default the current time
    :return: the new, empty directory; ``-2``, ``-3``... is appended on collision
    """
    now = now or datetime.now()  # noqa: DTZ005
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", board)
    base = f"{now.strftime('%Y%m%d-%H%M%S')}-{safe}"
    results_dir.mkdir(parents=True, exist_ok=True)
    n = 1
    while True:
        path = results_dir / (base if n == 1 else f"{base}-{n}")
        try:
            path.mkdir()
        except FileExistsError:
            n += 1
        else:
            return path


def write_record(run_dir: Path, record: RunRecord) -> None:
    """Write ``run.json`` atomically.

    :param run_dir: the run's directory
    :param record: the record to store
    """
    tmp = run_dir / f"{_RECORD_FILE}.tmp"
    tmp.write_text(json.dumps(asdict(record), indent=2), encoding="utf-8")
    os.replace(tmp, run_dir / _RECORD_FILE)


def read_record(run_dir: Path) -> RunRecord | None:
    """Read ``run.json``.

    :param run_dir: the run's directory
    :return: the record, or None when it is missing or corrupt
    """
    try:
        data = json.loads((run_dir / _RECORD_FILE).read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return None
        known = {f.name for f in fields(RunRecord)}
        return RunRecord(**{k: v for k, v in data.items() if k in known})
    except (OSError, ValueError, TypeError):
        return None


def list_runs(results_dir: Path) -> list[tuple[Path, RunRecord]]:
    """List readable runs, newest first.

    :param results_dir: parent of all run directories
    :return: (directory, record) pairs; a missing directory gives ``[]``
    """
    try:
        children = [p for p in results_dir.iterdir() if p.is_dir()]
    except OSError:
        return []
    runs = [(p, r) for p in children if (r := read_record(p)) is not None]
    return sorted(runs, key=lambda item: _sort_key(item[1]), reverse=True)


def _sort_key(record: RunRecord) -> float:
    """``started_at`` as a float; a missing or non-numeric value sorts as 0.0 (oldest)."""
    value = record.started_at
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    return float(value)


def delete_run(results_dir: Path, run_id: str) -> None:
    """Delete one run directory.

    :param results_dir: parent of all run directories
    :param run_id: the run's directory name
    :raises ValueError: if it does not resolve to a direct child of ``results_dir``
    :raises OSError: if (part of) the directory cannot be deleted; a directory
        that is already gone counts as deleted
    """
    target = (results_dir / run_id).resolve()
    if target.parent != results_dir.resolve():
        msg = f"not a run directory: {run_id!r}"
        raise ValueError(msg)
    try:
        shutil.rmtree(target)
    except FileNotFoundError:
        if target.exists():
            raise


def shown_outcome(outcome: str | None, *, running: bool) -> str:
    """The outcome to display for a run.

    :param outcome: the recorded outcome; None until the run finished
    :param running: whether the run is this process's active run
    :return: the outcome, ``running``, or ``interrupted`` for a run that never
        finished (the UI was killed or stopped while it ran)
    """
    if outcome:
        return outcome
    return "running" if running else "interrupted"


def test_states(progress_path: Path) -> dict[str, str]:
    """Fold a progress JSONL file into each test's latest state.

    :param progress_path: the run's progress file
    :return: node id to running, passed, failed, skipped or error, in start order
    """
    states: dict[str, str] = {}
    try:
        lines = progress_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return states
    for line in lines:
        try:
            event = json.loads(line)
            nodeid = event["nodeid"]
            kind = event["event"]
        except (ValueError, KeyError, TypeError):
            continue
        if kind == "start":
            states[nodeid] = "running"
        elif kind == "report":
            when, outcome = event.get("when"), event.get("outcome")
            if outcome == "skipped":
                states[nodeid] = "skipped"
            elif when == "call":
                states[nodeid] = outcome
            elif when in ("setup", "teardown") and outcome == "failed":
                states[nodeid] = "error"
    return states


# The name starts with "test_" but it is not a pytest test.
test_states.__test__ = False  # type: ignore[attr-defined]


def junit_cases(junit_path: Path) -> list[CaseResult]:
    """List the test cases of a junit report.

    :param junit_path: the run's ``junit.xml``
    :return: one entry per test case; ``[]`` when unreadable
    """
    try:
        root = ET.parse(junit_path).getroot()  # noqa: S314
    except (OSError, ET.ParseError):
        return []
    cases = []
    for case in root.iter("testcase"):
        outcome, message = "passed", ""
        for child, name in (("failure", "failed"), ("error", "error"), ("skipped", "skipped")):
            node = case.find(child)
            if node is not None:
                outcome = name
                message = node.get("message") or (node.text or "").strip()
                break
        try:
            duration = float(case.get("time", 0))
        except ValueError:
            duration = 0.0
        cases.append(CaseResult(case.get("classname", ""), case.get("name", ""),
                                outcome, duration, message))
    return cases
