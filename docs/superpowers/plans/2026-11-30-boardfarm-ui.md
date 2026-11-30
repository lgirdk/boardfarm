# boardfarm_ui Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A local, single-user NiceGUI cockpit (`boardfarm-ui`) that loads inventories/envs, deploys one board in-process, gives live device terminals and a Python shell, runs pytest suites as subprocesses, and browses results — in a browser or a native window.

**Architecture:** One Python process. NiceGUI pages call plain Python service objects held in one `AppState` (settings, `InventoryStore`, `Deployment`, `TestRunExecutor`). `Deployment` mirrors `boardfarm3/api/session.py` `Session` but has no web transport: it imports boardfarm's transport-free pieces (`RuntimeContext`, `ExecutionQueue`, `Holds`, `EventBuffer`/`ConsoleCapture`, `Fanout`, `PyShell`) and bridges console output to `ui.xterm`. Test runs are `python -m pytest` subprocesses with the pytest-boardfarm progress plugin.

**Tech Stack:** Python ≥ 3.11, NiceGUI 4.1 (`ui.xterm`, `nicegui.testing` user fixture), pywebview (optional `[native]`), hatchling, pytest + pytest-asyncio.

**Spec:** `boardfarm/docs/superpowers/specs/2026-11-30-boardfarm-ui-design.md`

## Global Constraints

- Code lives in `boardfarm/boardfarm_ui/` (project dir) with the importable package at `boardfarm/boardfarm_ui/boardfarm_ui/`; tests at `boardfarm/boardfarm_ui/tests/`.
- **Never modify** anything under `boardfarm/boardfarm3`, `boardfarm/control`, `boardfarm-docsis/`, `pytest-boardfarm/`. Import transport-free code; copy (with a `# Copied from boardfarm3/api/<file> @ 8c77895a` comment) what is private or WebSocket-coupled.
- `requires-python = ">=3.11"`; distribution name `boardfarm-ui`; entry point `boardfarm-ui = "boardfarm_ui.cli:main"`.
- Dependencies: `boardfarm3[api]`, `pytest_boardfarm3`, `nicegui>=4.1,<5`. Extra `native = ["nicegui[native]>=4.1,<5"]`. Extra `dev = ["pytest", "pytest-asyncio"]`.
- Server binds `127.0.0.1:8080` by default. No auth, no lockable resources, no AI/Jira/UIM, no hand-written REST endpoints.
- No CDN/remote assets at runtime: fonts vendored under `boardfarm_ui/static/fonts/`, xterm comes bundled in NiceGUI.
- Settings file: `$BOARDFARM_UI_CONFIG_DIR/settings.json`, else `$XDG_CONFIG_HOME/boardfarm_ui/settings.json`, else `~/.config/boardfarm_ui/settings.json`.
- Default results dir `./results` (resolved against the launch cwd). Run dir name `<YYYYMMDD-HHMMSS>-<board>`.
- Themes: `classic` (dark, default), `blueprint`, `evergreen` (light) — tokens copied from studio.
- One deployment and one test run at a time; interact and run are mutually exclusive.
- All blocking work off the NiceGUI event loop (`ExecutionQueue.submit`, `run_in_executor`, `nicegui.run.io_bound`).
- Dev environment: a dedicated venv, not the user's lgi venv:
  `python3 -m venv ~/.venvs/boardfarm-ui && . ~/.venvs/boardfarm-ui/bin/activate && pip install -e boardfarm[api] -e pytest-boardfarm -e "boardfarm/boardfarm_ui[dev]"` (run from `simple_ui/`).
- Commits go to branch `feat/boardfarm-ui` in the `boardfarm` repo (currently on `master`). All `pytest` commands below run from `boardfarm/boardfarm_ui/`.

## Review Focus

1. **Same inventory file loaded twice / reloaded** — must not flag its own boards as conflicts (Task 2 test `test_same_file_twice_is_not_a_conflict`).
2. **Inventory file changed or deleted on disk after loading** — Reload shows a per-file error, its boards disappear, nothing crashes (Task 2 test `test_reload_reports_deleted_file`).
3. **Browser tab closed/reopened or navigated away mid-boot** — state lives in `AppState`, the Interact page reattaches and shows `booting` with the log so far (Task 10 test `test_interact_reattaches_during_boot`).
4. **Stop on a run whose process ignores SIGTERM or spawned children** — process group is SIGKILLed after the grace period and the run is recorded `cancelled` (Task 5 test `test_stop_kills_process_group_ignoring_sigterm`).
5. **Corrupt `run.json` / missing results dir** — Results lists the other runs; a missing dir lists nothing; an unwritable dir makes Launch show an error instead of crashing (Task 3 `test_list_runs_skips_corrupt`, Task 5 `test_start_unwritable_results_dir`).

---

### Task 1: Package skeleton and settings persistence

**Files:**
- Create: `boardfarm_ui/pyproject.toml`, `boardfarm_ui/README.md` (stub: one paragraph + dev install line), `boardfarm_ui/boardfarm_ui/__init__.py`, `boardfarm_ui/boardfarm_ui/settings.py`
- Create: `boardfarm_ui/tests/__init__.py`, `boardfarm_ui/tests/conftest.py`, `boardfarm_ui/tests/test_settings.py`
- Commit also: `docs/superpowers/specs/2026-11-30-boardfarm-ui-design.md`, this plan

(Paths in this plan are relative to `boardfarm/` unless they start with `boardfarm_ui/boardfarm_ui/` — which is the package.)

**Interfaces:**
- Produces:
  - `THEMES: tuple[str, ...] = ("classic", "blueprint", "evergreen")`
  - `@dataclass class Settings: inventories: list[str]; envs: list[str]; theme: str = "classic"; results_dir: str = "./results"; test_dir: str = ""; last_board: str = ""; last_env: str = ""`
  - `config_dir() -> Path`, `settings_path() -> Path` (= `config_dir() / "settings.json"`)
  - `load_settings(path: Path | None = None) -> Settings`
  - `save_settings(settings: Settings, path: Path | None = None) -> None`

- [ ] **Step 1: Branch**

Run: `cd boardfarm && git switch -c feat/boardfarm-ui` — Expected: `Switched to a new branch 'feat/boardfarm-ui'`.

- [ ] **Step 2: Write `pyproject.toml`**

hatchling backend; `[project]` per Global Constraints; `[project.scripts] boardfarm-ui = "boardfarm_ui.cli:main"`; `[tool.hatch.build.targets.wheel] packages = ["boardfarm_ui"]`; pytest config:
```toml
[tool.pytest.ini_options]
testpaths = ["tests"]
asyncio_mode = "auto"
main_file = "tests/ui_main.py"
addopts = "-p nicegui.testing.user_plugin -p no:randomly -p no:cacheprovider"
```
`tests/conftest.py`: autouse fixture setting `BOARDFARM_UI_CONFIG_DIR` to `tmp_path / "cfg"` via `monkeypatch`.

- [ ] **Step 3: Write the failing tests** (`tests/test_settings.py`)

```python
def test_defaults_when_missing(tmp_path):
    s = load_settings(tmp_path / "nope.json")
    assert s == Settings(inventories=[], envs=[])
    assert s.theme == "classic" and s.results_dir == "./results"

def test_round_trip(tmp_path):
    p = tmp_path / "s.json"
    save_settings(Settings(inventories=["/a.json"], envs=["/e.json"], theme="evergreen", last_board="b1"), p)
    assert load_settings(p).inventories == ["/a.json"]
    assert load_settings(p).theme == "evergreen"

def test_corrupt_file_gives_defaults_and_backup(tmp_path):
    p = tmp_path / "s.json"; p.write_text("{not json")
    assert load_settings(p) == Settings(inventories=[], envs=[])
    assert (tmp_path / "s.json.bak").read_text() == "{not json"

def test_unknown_keys_ignored_and_bad_theme_reset(tmp_path):
    p = tmp_path / "s.json"; p.write_text('{"theme": "neon", "foo": 1, "envs": ["/e"]}')
    s = load_settings(p)
    assert s.theme == "classic" and s.envs == ["/e"]

def test_config_dir_env_override(monkeypatch, tmp_path):
    monkeypatch.setenv("BOARDFARM_UI_CONFIG_DIR", str(tmp_path / "x"))
    assert settings_path() == tmp_path / "x" / "settings.json"
```

- [ ] **Step 4: Run to see them fail**

Run: `pytest tests/test_settings.py -q` — Expected: FAIL / ImportError (`boardfarm_ui.settings`).

- [ ] **Step 5: Implement `boardfarm_ui/boardfarm_ui/settings.py`**

Atomic save: write `path.with_suffix(".json.tmp")` then `os.replace`; create parent dirs. Corrupt file: copy to `<name>.bak`, log a warning, return defaults.

- [ ] **Step 6: Install and run**

Run: `pip install -e "boardfarm_ui[dev]"` (venv per Global Constraints) then `pytest tests/test_settings.py -q` — Expected: `5 passed`.

- [ ] **Step 7: Commit**

```bash
git add boardfarm_ui docs/superpowers/specs/2026-11-30-boardfarm-ui-design.md docs/superpowers/plans/2026-11-30-boardfarm-ui.md
git commit -m "feat(ui): add boardfarm_ui package skeleton and settings"
```

---

### Task 2: Inventory and environment store

**Files:**
- Create: `boardfarm_ui/boardfarm_ui/inventory.py`
- Test: `boardfarm_ui/tests/test_inventory.py`

**Interfaces:**
- Consumes: `boardfarm3.lib.boardfarm_config.select_inventory(full_inventory, board) -> dict` (mutates its input — always pass a deep copy).
- Produces:
  - `class ConfigFileError(Exception)` with attributes `path: Path`, `reason: str`
  - `@dataclass(frozen=True) class BoardInfo: name: str; source: Path; location: str | None; devices: tuple[tuple[str, str], ...]  # (name, type)`; `conflict: bool`
  - `class InventoryStore`:
    - `add_inventory(path: Path) -> None` / `remove_inventory(path: Path) -> None`
    - `add_env(path: Path) -> None` / `remove_env(path: Path) -> None`
    - `reload() -> dict[Path, str]` (path → error text; files stay listed)
    - properties `inventories: list[Path]`, `envs: list[Path]`, `errors: dict[Path, str]`
    - `boards() -> list[BoardInfo]` (sorted by name), `selectable_boards() -> list[str]`
    - `board_devices(name: str) -> list[dict]` (resolved incl. location devices)
    - `inventory_payload(name: str) -> dict` → `{name: <entry>, "locations": <merged locations>}`, deep copies
    - `env_data(path: Path) -> dict` (deep copy)

Rules: a board is any top-level key except `"locations"` whose value is a dict with a `"devices"` list. Paths are stored resolved (`Path.resolve()`), so the same file added twice is a no-op. Same board name in two different files → every copy `conflict=True`, excluded from `selectable_boards()`, and `board_devices`/`inventory_payload` raise `ValueError`. Same location name in two files with different content → boards referencing it are `conflict=True`. Unknown board → `KeyError`. Env file must be a JSON object with an `"environment_def"` object.

- [ ] **Step 1: Write the failing tests** — fixtures `example_inv` / `example_env` live in `tests/conftest.py` and copy `boardfarm3/configs/boardfarm_config_example.json` (board `prplos-docker-1`) and `boardfarm_env_example.json` (paths resolved relative to the `boardfarm/` repo root, i.e. `Path(__file__).parents[2] / "boardfarm3" / "configs"`) into `tmp_path`.

```python
def test_add_inventory_lists_boards(example_inv):
    st = InventoryStore(); st.add_inventory(example_inv)
    [b] = st.boards()
    assert b.name == "prplos-docker-1" and not b.conflict
    assert ("board", "bf_cpe") in b.devices
    assert st.selectable_boards() == ["prplos-docker-1"]

def test_same_file_twice_is_not_a_conflict(example_inv):
    st = InventoryStore(); st.add_inventory(example_inv); st.add_inventory(example_inv)
    assert len(st.inventories) == 1 and not st.boards()[0].conflict

def test_duplicate_board_across_files_conflicts(example_inv, tmp_path):
    copy = tmp_path / "other.json"; copy.write_text(example_inv.read_text())
    st = InventoryStore(); st.add_inventory(example_inv); st.add_inventory(copy)
    assert [b.conflict for b in st.boards()] == [True, True]
    assert st.selectable_boards() == []
    with pytest.raises(ValueError): st.inventory_payload("prplos-docker-1")

def test_location_devices_resolved_without_mutation(tmp_path):
    inv = {"b1": {"location": "lab1", "devices": [{"name": "board", "type": "bf_cpe"}]},
           "locations": {"lab1": {"devices": [{"name": "wan", "type": "bf_wan"}]}}}
    p = tmp_path / "i.json"; p.write_text(json.dumps(inv))
    st = InventoryStore(); st.add_inventory(p)
    assert [d["name"] for d in st.board_devices("b1")] == ["board", "wan"]
    assert [d["name"] for d in st.board_devices("b1")] == ["board", "wan"]   # second call identical
    assert st.inventory_payload("b1")["b1"]["location"] == "lab1"

def test_invalid_json_raises(tmp_path):
    p = tmp_path / "bad.json"; p.write_text("{")
    with pytest.raises(ConfigFileError): InventoryStore().add_inventory(p)

def test_env_requires_environment_def(tmp_path, example_env):
    st = InventoryStore(); st.add_env(example_env)
    assert "environment_def" in st.env_data(example_env)
    p = tmp_path / "e.json"; p.write_text("{}")
    with pytest.raises(ConfigFileError): st.add_env(p)

def test_reload_reports_deleted_file(example_inv):
    st = InventoryStore(); st.add_inventory(example_inv)
    example_inv.unlink()
    errors = st.reload()
    assert example_inv.resolve() in errors and st.boards() == []
    assert st.inventories == [example_inv.resolve()]
```

- [ ] **Step 2: Run to see them fail** — `pytest tests/test_inventory.py -q` → ImportError.
- [ ] **Step 3: Implement `inventory.py`** per the rules above.
- [ ] **Step 4: Run** — `pytest tests/test_inventory.py -q` → `7 passed`.
- [ ] **Step 5: Commit** — `git commit -am "feat(ui): add inventory/env store with merge and conflict detection"` (add new files first).

---

### Task 3: Run records and result parsing

**Files:**
- Create: `boardfarm_ui/boardfarm_ui/runs.py`
- Test: `boardfarm_ui/tests/test_runs.py`

**Interfaces:**
- Consumes: `pytest_boardfarm3.api.results.junit_counts(path) -> dict[str,int] | None`.
- Produces:
  - `@dataclass class RunRecord: run_id: str; runner: str; board: str; env_path: str; inventory_paths: list[str]; test_dir: str; selected: list[str]; test_names: str = ""; extra_args: list[str] = []; skip_boot: bool = False; started_at: float = 0.0; finished_at: float | None = None; exit_code: int | None = None; outcome: str | None = None; cancelled: bool = False; counts: dict[str, int] = {"passed":0,"failed":0,"error":0,"skipped":0}`
  - `new_run_dir(results_dir: Path, board: str, now: datetime | None = None) -> Path` — creates `<YYYYMMDD-HHMMSS>-<safe board>`; `safe = re.sub(r"[^A-Za-z0-9._-]", "_", board)`; on collision append `-2`, `-3`, …
  - `write_record(run_dir: Path, record: RunRecord) -> None` (atomic `run.json`)
  - `read_record(run_dir: Path) -> RunRecord | None` (None if missing/corrupt)
  - `list_runs(results_dir: Path) -> list[tuple[Path, RunRecord]]` — newest `started_at` first; missing dir → `[]`
  - `delete_run(results_dir: Path, run_id: str) -> None` — `ValueError` if the resolved path is not a direct child of `results_dir`
  - `test_states(progress_path: Path) -> dict[str, str]` — insertion-ordered nodeid → `running|passed|failed|skipped|error`
  - `@dataclass class CaseResult: classname: str; name: str; outcome: str; duration: float; message: str`
  - `junit_cases(junit_path: Path) -> list[CaseResult]` (`[]` if unreadable)

`test_states` rules over the JSONL events written by `pytest_boardfarm3/api/progress.py`: `start` → `running`; `report` with `when=="call"` → its `outcome`; `report` with `outcome=="skipped"` (any phase) → `skipped`; `report` with `when` in setup/teardown and `outcome=="failed"` → `error`; undecodable lines skipped.

- [ ] **Step 1: Write the failing tests**

```python
def test_new_run_dir_name_and_collision(tmp_path):
    t = datetime(2026, 11, 30, 10, 5, 9)
    a = new_run_dir(tmp_path, "lab/board 1", t); b = new_run_dir(tmp_path, "lab/board 1", t)
    assert a.name == "20261130-100509-lab_board_1" and b.name.endswith("-2") and a.is_dir()

def test_record_round_trip_and_listing_order(tmp_path):
    for i, ts in enumerate([100.0, 300.0, 200.0]):
        d = tmp_path / f"r{i}"; d.mkdir()
        write_record(d, RunRecord(run_id=d.name, runner="pytest", board="b", env_path="e",
                                  inventory_paths=[], test_dir="t", selected=[], started_at=ts))
    assert [r.started_at for _, r in list_runs(tmp_path)] == [300.0, 200.0, 100.0]

def test_list_runs_skips_corrupt(tmp_path):
    (tmp_path / "bad").mkdir(); (tmp_path / "bad" / "run.json").write_text("{")
    (tmp_path / "empty").mkdir()
    assert list_runs(tmp_path) == [] and list_runs(tmp_path / "missing") == []

def test_delete_run_refuses_traversal(tmp_path):
    with pytest.raises(ValueError): delete_run(tmp_path, "../etc")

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
```

- [ ] **Step 2: Run to see them fail** — `pytest tests/test_runs.py -q`.
- [ ] **Step 3: Implement `runs.py`.**
- [ ] **Step 4: Run** — `pytest tests/test_runs.py -q` → `6 passed`.
- [ ] **Step 5: Commit** — `feat(ui): add run records and progress/junit parsing`.

---

### Task 4: Test runner interface, PytestRunner, robot stub

**Files:**
- Create: `boardfarm_ui/boardfarm_ui/runners/__init__.py`, `runners/base.py`, `runners/pytest_runner.py`, `runners/robot_runner.py`
- Test: `boardfarm_ui/tests/test_runners.py`

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) class TestItem: nodeid: str` with property `file -> str` (part before the first `::`)
  - `@dataclass class RunSpec: board: str; inventory_file: Path; env_file: Path; test_dir: Path; selected: list[str]; test_names: str = ""; extra_args: list[str] = field(default_factory=list); skip_boot: bool = False`
  - `class CollectError(Exception)` (message includes the last 20 output lines)
  - `class TestRunner(Protocol)`: `name: str`; `label: str`; `availability() -> str | None`; `collect(test_dir: Path) -> list[TestItem]` (blocking); `build(spec: RunSpec, run_dir: Path) -> tuple[list[str], dict[str, str]]`; `final_outcome(exit_code: int, *, cancelled: bool) -> str`
  - `default_runners() -> dict[str, TestRunner]` → `{"pytest": PytestRunner(), "robot": RobotRunner()}` (in `runners/__init__.py`)

PytestRunner:
- `collect`: `[sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider", "-p", "no:randomly"]`, `cwd=test_dir`, timeout 120 s; keep stdout lines containing `::` that don't start with whitespace; exit code 5 → `[]`; any other non-zero → `CollectError`.
- `build` argv (exact order):
  ```
  [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-p", "pytest_boardfarm3.api.progress",
   f"--board-name={board}", f"--env-config={env_file}", f"--inventory-config={inventory_file}",
   f"--junitxml={run_dir}/junit.xml", f"--html={run_dir}/report.html", "--self-contained-html",
   f"--save-console-logs={run_dir}/console-logs", "--capture=tee-sys", f"--rootdir={test_dir}",
   ["--skip-boot"], *extra_args, [f"--test-names={test_names}"], *selected]
  ```
  env: `os.environ` copy minus `PYTEST_ADDOPTS`, `PYTEST_PLUGINS`; plus `PYTHONUNBUFFERED=1`, `BOARDFARM_RUN_PROGRESS=<run_dir>/progress.jsonl`.
- `final_outcome`: delegate to `pytest_boardfarm3.api.results.outcome(exit_code, cancelled=cancelled)`.
- `availability()`: `None`. `label = "pytest"`.

RobotRunner: `label = "robot"`; `availability()` returns `"not available yet — robotframework-boardfarm not implemented"`; `collect`/`build` raise `NotImplementedError`.

- [ ] **Step 1: Write the failing tests**

```python
def test_collect_real_suite(tmp_path):
    (tmp_path / "test_a.py").write_text("def test_one(): pass\ndef test_two(): pass\n")
    items = PytestRunner().collect(tmp_path)
    assert [i.nodeid for i in items] == ["test_a.py::test_one", "test_a.py::test_two"]
    assert items[0].file == "test_a.py"

def test_collect_empty_dir_returns_empty(tmp_path):
    assert PytestRunner().collect(tmp_path) == []

def test_collect_syntax_error_raises(tmp_path):
    (tmp_path / "test_bad.py").write_text("def (:\n")
    with pytest.raises(CollectError): PytestRunner().collect(tmp_path)

def test_build_argv_and_env(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTEST_ADDOPTS", "-x")
    spec = RunSpec(board="b1", inventory_file=tmp_path/"i.json", env_file=tmp_path/"e.json",
                   test_dir=tmp_path/"suite", selected=["test_a.py::test_one"],
                   test_names="MVX_TST-1", extra_args=["-v"], skip_boot=True)
    argv, env = PytestRunner().build(spec, tmp_path / "run")
    assert argv[1:7] == ["-m", "pytest", "-p", "no:cacheprovider", "-p", "pytest_boardfarm3.api.progress"]
    assert "--board-name=b1" in argv and "--skip-boot" in argv and "--self-contained-html" in argv
    assert f"--rootdir={tmp_path/'suite'}" in argv
    assert argv[-3:] == ["-v", "--test-names=MVX_TST-1", "test_a.py::test_one"]
    assert "PYTEST_ADDOPTS" not in env and env["PYTHONUNBUFFERED"] == "1"
    assert env["BOARDFARM_RUN_PROGRESS"] == str(tmp_path / "run" / "progress.jsonl")

def test_robot_unavailable():
    r = default_runners()["robot"]
    assert "not available yet" in r.availability()
```

- [ ] **Step 2: Run to see them fail** — `pytest tests/test_runners.py -q`.
- [ ] **Step 3: Implement the runners package.**
- [ ] **Step 4: Run** — `pytest tests/test_runners.py -q` → `5 passed`.
- [ ] **Step 5: Commit** — `feat(ui): add test runner interface, pytest runner and robot stub`.

---

### Task 5: Test run executor

**Files:**
- Create: `boardfarm_ui/boardfarm_ui/run_executor.py`
- Test: `boardfarm_ui/tests/test_run_executor.py`, shared fakes in `boardfarm_ui/tests/fakes.py` (create)

**Interfaces:**
- Consumes: `RunSpec`, `TestRunner` (Task 4); `RunRecord`, `new_run_dir`, `write_record` (Task 3); `junit_counts`, `read_progress` from `pytest_boardfarm3.api.results`.
- Produces:
  - `class RunBusy(RuntimeError)`, `class RunStartError(RuntimeError)`
  - `@dataclass class LaunchRequest: runner: str; board: str; inventory: dict; env: dict; env_path: str; inventory_paths: list[str]; test_dir: Path; selected: list[str]; test_names: str = ""; extra_args: list[str] = field(default_factory=list); skip_boot: bool = False`
  - `@dataclass class ActiveRun: run_dir: Path; record: RunRecord; lines: collections.deque[str]  # maxlen 5000`; `done: asyncio.Event`
  - `class TestRunExecutor`:
    - `__init__(self, results_dir: Path, runners: Mapping[str, TestRunner])`
    - `active: ActiveRun | None`; `last: ActiveRun | None`
    - `add_line_listener(cb: Callable[[str], None]) -> None` / `remove_line_listener(cb)`
    - `async start(req: LaunchRequest) -> ActiveRun` — `RunBusy` if one is active; `RunStartError` if the runner is unavailable or the results dir can't be created/written
    - `async stop(grace: float = 10.0) -> None`
    - `async wait() -> None` (until the active run, if any, finishes)

Behaviour: `start` makes the run dir, writes `inventory.json` (= `req.inventory`) and `env.json` there, builds `RunSpec` pointing at those copies, writes an initial `run.json`, spawns `asyncio.create_subprocess_exec(*argv, cwd=test_dir, env=env, stdout=PIPE, stderr=STDOUT, start_new_session=True)`. A reader task appends each decoded line to `stdout.log`, the deque and listeners. On exit: `exit_code`, `finished_at`, `outcome = runner.final_outcome(code, cancelled=...)`, `counts = junit_counts(junit.xml) or read_progress(progress.jsonl).counts`, `write_record`, `last = active`, `active = None`, `done.set()`. `stop`: `os.killpg(pgid, SIGTERM)`, wait `grace`, then `SIGKILL`; sets `record.cancelled = True`.

- [ ] **Step 1: Write the failing tests** — a `FakeRunner` in `tests/fakes.py` whose `build` returns `[sys.executable, "-c", <script>]` and `final_outcome` mirrors pytest (0→passed, cancelled→cancelled, else failed).

```python
async def test_run_streams_and_records(tmp_path):
    ex = TestRunExecutor(tmp_path / "res", {"fake": FakeRunner("print('hello'); print('world')")})
    seen = []; ex.add_line_listener(seen.append)
    run = await ex.start(req(tmp_path, runner="fake")); await ex.wait()
    assert seen == ["hello", "world"]
    assert (run.run_dir / "stdout.log").read_text().splitlines() == ["hello", "world"]
    rec = read_record(run.run_dir)
    assert rec.exit_code == 0 and rec.outcome == "passed" and rec.finished_at
    assert json.loads((run.run_dir / "inventory.json").read_text()) == req(tmp_path).inventory
    assert ex.active is None

async def test_second_start_is_busy(tmp_path):
    ex = TestRunExecutor(tmp_path / "res", {"fake": FakeRunner("import time; time.sleep(5)")})
    await ex.start(req(tmp_path, runner="fake"))
    with pytest.raises(RunBusy): await ex.start(req(tmp_path, runner="fake"))
    await ex.stop(grace=1)

async def test_stop_kills_process_group_ignoring_sigterm(tmp_path):
    script = ("import signal,subprocess,time; signal.signal(signal.SIGTERM, signal.SIG_IGN);"
              "subprocess.Popen(['sleep','60']); print('ready', flush=True); time.sleep(60)")
    ex = TestRunExecutor(tmp_path / "res", {"fake": FakeRunner(script)})
    run = await ex.start(req(tmp_path, runner="fake"))
    await wait_for_line(run, "ready")
    await ex.stop(grace=0.5)
    rec = read_record(run.run_dir)
    assert rec.cancelled and rec.outcome == "cancelled"
    assert subprocess.run(["pgrep", "-g", str(run.pgid)], capture_output=True).stdout == b""

async def test_unavailable_runner_refused(tmp_path):
    ex = TestRunExecutor(tmp_path / "res", default_runners())
    with pytest.raises(RunStartError, match="not available"): await ex.start(req(tmp_path, runner="robot"))

async def test_start_unwritable_results_dir(tmp_path):
    ro = tmp_path / "ro"; ro.mkdir(); ro.chmod(0o500)
    ex = TestRunExecutor(ro / "res", {"fake": FakeRunner("pass")})
    with pytest.raises(RunStartError): await ex.start(req(tmp_path, runner="fake"))
```
(`ActiveRun` therefore also carries `pgid: int`.)

- [ ] **Step 2: Run to see them fail** — `pytest tests/test_run_executor.py -q`.
- [ ] **Step 3: Implement `run_executor.py`.**
- [ ] **Step 4: Run** — `pytest tests/test_run_executor.py -q` → `5 passed`.
- [ ] **Step 5: Commit** — `feat(ui): add subprocess test run executor with stop and records`.

---

### Task 6: Console and Python-shell bridges

**Files:**
- Create: `boardfarm_ui/boardfarm_ui/_console_threads.py` (copy of `_Reader`, `_Writer`, `_set_nonblocking`, `_restore_flags` from `boardfarm3/api/terminal.py`, with the "Copied from" comment)
- Create: `boardfarm_ui/boardfarm_ui/consoles.py`
- Test: `boardfarm_ui/tests/test_consoles.py`, helper `boardfarm_ui/tests/_cat_console.py` (copy of `boardfarm/unittests/api/_cat_console.py`)

**Interfaces:**
- Consumes: `boardfarm3.api.execution.ExecutionQueue` (`.holds`, `wait_idle(frozenset)`); `boardfarm3.api.holds.ALL`; `boardfarm3.api.terminal_io.Fanout(loop)` (`subscribe() -> asyncio.Queue[str|None]`, `unsubscribe`, `publish`, `close`); `boardfarm3.api.pyshell.PyShell(namespace, queue)` (`attach(cols, rows, on_output=, on_exit=) -> int` blocking, `write(bytes)`, `resize(rows, cols)`, `interrupt()`, `close()` blocking) and `build_namespace(runtime)`; `BoardfarmPexpect.add_raw_listener/remove_raw_listener`.
- Produces:
  - `SCROLLBACK_CHARS = 200_000`
  - `class ControlRefused(RuntimeError)` (message = conflicting hold reason)
  - `class ConsoleBridge`: `__init__(self, device: str, console_name: str, console, queue: ExecutionQueue, loop: asyncio.AbstractEventLoop)`; `key: str` (`"<device>/<console>"`); `controlled: bool`; `dead: bool`; `subscribe() -> tuple[str, asyncio.Queue[str | None]]` (scrollback snapshot + live queue); `unsubscribe(q)`; `async take_control() -> None`; `async release_control() -> None`; `send(data: str) -> None` (dropped unless controlled); `async close() -> None`
  - `class ShellBridge`: `__init__(self, namespace: dict, queue: ExecutionQueue, loop)`; `is_open: bool`; `subscribe`/`unsubscribe` as above; `async open(cols: int = 80, rows: int = 24) -> None`; `send(data: str)`; `resize(rows: int, cols: int)`; `interrupt()`; `async close()`
  - `class ConsoleRegistry`: `__init__(self, queue, loop)`; `list_consoles(device_manager) -> dict[str, list[str]]` (device name → console names from `get_interactive_consoles()`); `get(device_manager, device: str, console: str) -> ConsoleBridge` (created once, cached); `shell(namespace_factory: Callable[[], dict]) -> ShellBridge` (created once); `async close_all() -> None` (all consoles, then shell)
  - `build_shell_namespace(runtime) -> dict` — `build_namespace(runtime)` + `boardfarm_config` (= `runtime.config`) + each device by name (`re.sub(r"\W", "_", name)`, prefixed `_` if it starts with a digit; never overwrite an existing key)

Behaviour: a bridge registers `console.add_raw_listener` at construction; the listener appends to scrollback (lock-protected, trimmed to `SCROLLBACK_CHARS`) and `fanout.publish`es. `take_control`: `holds.try_hold(device, f"device {device} held by a UI terminal")` → `ControlRefused` on conflict; `await queue.wait_idle(frozenset({device}))`; start `_Reader(console, on_eof=self._on_eof)` and `_Writer(console)`. `release_control`: stop writer then reader, waiting for both threads without blocking the loop (poll `is_alive()` with `asyncio.sleep(0.02)`), then `holds.release(device)`. `_on_eof` (reader thread): mark `dead`, `fanout.close()`, schedule `release_control` on the loop. Shell `open`: `try_hold(ALL, "Python shell is open")` → `ControlRefused`; `await queue.wait_idle(frozenset({ALL}))`; `PyShell.attach` in `loop.run_in_executor`; `on_output` → scrollback + publish; `on_exit` → mark closed and release the `ALL` hold. Shell `close`: `PyShell.close` in executor, release `ALL`.

- [ ] **Step 1: Write the failing tests** (real `ExecutionQueue`, real `CatConsole`)

```python
async def test_output_reaches_subscriber_and_scrollback(cat):
    q = ExecutionQueue(); br = ConsoleBridge("dut", "console", cat, q, asyncio.get_running_loop())
    await br.take_control(); _, live = br.subscribe()
    br.send("hello\n")
    assert "hello" in await read_until(live, "hello")
    snapshot, _ = br.subscribe()
    assert "hello" in snapshot
    await br.close()

async def test_send_ignored_without_control(cat):
    br = ConsoleBridge("dut", "console", cat, ExecutionQueue(), asyncio.get_running_loop())
    br.send("x\n"); assert not br.controlled
    await br.close()

async def test_take_control_holds_device_and_release_frees_it(cat):
    q = ExecutionQueue(); br = ConsoleBridge("dut", "console", cat, q, asyncio.get_running_loop())
    await br.take_control()
    assert q.holds.is_held("dut")
    await br.release_control()
    assert not q.holds.is_held("dut")
    await br.close()

async def test_shell_holds_all_and_blocks_terminal(cat):
    q = ExecutionQueue(); loop = asyncio.get_running_loop()
    shell = ShellBridge({"x": 41}, q, loop); await shell.open()
    br = ConsoleBridge("dut", "console", cat, q, loop)
    with pytest.raises(ControlRefused): await br.take_control()
    _, live = shell.subscribe(); shell.send("x + 1\r")
    assert "42" in await read_until(live, "42")
    await shell.close(); assert not q.holds.is_held(ALL)
    await br.close()

async def test_console_eof_releases_hold(cat):
    q = ExecutionQueue(); br = ConsoleBridge("dut", "console", cat, q, asyncio.get_running_loop())
    await br.take_control(); cat.terminate(force=True)
    await wait_until(lambda: br.dead and not q.holds.is_held("dut"))

def test_build_shell_namespace_binds_devices(fake_runtime):   # devices "board", "lan-1", "1wan"
    ns = build_shell_namespace(fake_runtime)
    assert ns["board"] is fake_runtime.devices["board"] and "lan_1" in ns and "_1wan" in ns
    assert ns["boardfarm_config"] is fake_runtime.config and "device_manager" in ns
```
(`read_until`/`wait_until` are 5-second-timeout helpers in the test file; `fake_runtime` is a `SimpleNamespace` with `device_manager.get_devices_by_type(...)` returning the devices dict, `cmdline_args`, `options.legacy=False`, `config`.)

- [ ] **Step 2: Run to see them fail** — `pytest tests/test_consoles.py -q`.
- [ ] **Step 3: Copy the thread helpers, implement `consoles.py`.**
- [ ] **Step 4: Run** — `pytest tests/test_consoles.py -q` → `6 passed`.
- [ ] **Step 5: Commit** — `feat(ui): add console and python shell bridges`.

---

### Task 7: Deployment engine

**Files:**
- Create: `boardfarm_ui/boardfarm_ui/deployment.py`
- Test: `boardfarm_ui/tests/test_deployment.py`; add `FakeRuntime` and `fake_deploy_request(tmp_path, **overrides) -> DeployRequest` to `boardfarm_ui/tests/fakes.py`

**Interfaces:**
- Consumes: `RuntimeOptions`, `RuntimeContext` (`refresh_cmdline_args`, `resolve`, `register_devices`, `boot_blocking`, `release`, `device_manager`, `config`); `ExecutionQueue`, `Holds`, `JobState`; `EventBuffer`, `ConsoleCapture(buffer, log_dir=)` (`install`, `uninstall`); `ConsoleRegistry`, `build_shell_namespace` (Task 6); `BoardfarmDevice` for listing.
- Produces:
  - `class DeployState(str, Enum): IDLE="idle"; BOOTING="booting"; READY="ready"; FAILED="failed"; RELEASING="releasing"`
  - `class DeploymentBusy(RuntimeError)`, `class RedeployUnavailable(RuntimeError)`
  - `@dataclass class DeployRequest: board: str; inventory: dict; env: dict; env_path: str; console_log_dir: Path; skip_boot: bool = False; skip_contingency_checks: bool = False; ignore_devices: str = ""; legacy: bool = False; plugin_args: dict[str, str] = field(default_factory=dict)`
  - `reset_device_manager() -> None` (sets `boardfarm3.lib.device_manager._DEVICE_MANAGER_INSTANCE = None`)
  - `class Deployment`:
    - `__init__(self, runtime_factory: Callable[[RuntimeOptions], Any] = RuntimeContext)`
    - attributes: `state: DeployState`, `board: str | None`, `error: str | None` (formatted traceback), `log: EventBuffer | None`, `consoles: ConsoleRegistry | None`, `queue: ExecutionQueue | None`, `runtime`, `release_pending: bool`
    - `on_change(cb: Callable[[], None]) -> None`
    - `async deploy(req: DeployRequest) -> None` — `DeploymentBusy` unless `IDLE`; `RedeployUnavailable` if the DeviceManager singleton is still set
    - `devices() -> list[tuple[str, str, str]]` — (name, inventory type, class name)
    - `shell() -> ShellBridge`
    - `async add_marker(message: str) -> None` — logs `"#"*80` then `f"#{message.upper(): ^78}#"` at DEBUG on every logger whose name contains `"pexpect."` (as `boardfarm3/lib/interactive_shell.py` does). Pure logging, so it is never refused by holds (supersedes the spec's "disabled while held").
    - `async release() -> None`
    - `async shutdown(timeout: float = 120.0) -> list[str]` — release if deployed, bounded by `timeout`; returns device names that may still be held (empty on success) and logs a warning naming them

Flow of `deploy`: build `Holds`, `ExecutionQueue(holds=...)`, `EventBuffer()`, `ConsoleCapture(buffer, log_dir=req.console_log_dir)` → `install()`; `RuntimeOptions(board_name=req.board, skip_boot=..., skip_contingency_checks=..., ignore_devices=..., legacy=..., save_console_logs=str(req.console_log_dir), plugin_args=dict(req.plugin_args))`; runtime = factory(options); state `BOOTING`; submit `resolve({"inventory": req.inventory, "env": req.env})` + `register_devices()` on the queue; create `ConsoleRegistry(queue, loop)`; submit `boot_blocking` (`mode="async"` + `on_done`). `boot_blocking` handles `skip_boot` itself via boardfarm's `boardfarm_skip_boot` hook. Done → `READY`; error → `FAILED` with `"".join(traceback.format_exception(err))`. If `release_pending`, run the release immediately after. A failure in resolve/register also ends in `FAILED` (consoles stay `None`).

Flow of `release` (mirrors `Session.release`): if `BOOTING` → set `release_pending`, state `RELEASING`, return. Otherwise state `RELEASING`; `await consoles.close_all()`; `queue.cancel_pending()`; `await queue.submit(lambda: runtime.release(status), mode="sync", bypass_holds=True)` where status is `{"status": "success"}` if it was `READY` else `{"status": "failed", "exception": error}`; `finally`: `capture.uninstall()`, `queue.shutdown()`, `reset_device_manager()`, clear runtime/consoles, state `IDLE`. Every state change calls the `on_change` callbacks.

- [ ] **Step 1: Write the failing tests** — `FakeRuntime` modelled on `boardfarm/unittests/api/conftest.py` (records calls; optional `boot_error`; optional `boot_gate: threading.Event` to hold boot open; `device_manager` with `get_devices_by_type` returning `{}`); factory `lambda opts: fake` that also stores `opts`.

```python
async def test_deploy_ready_then_release(tmp_path):
    fake = FakeRuntime(); d = Deployment(lambda o: fake)
    await d.deploy(req(tmp_path)); await wait_until(lambda: d.state is DeployState.READY)
    await d.release()
    assert d.state is DeployState.IDLE
    assert fake.calls == ["resolve", "register_devices", "boot", "release:success"]

async def test_boot_failure_is_failed_with_traceback(tmp_path):
    d = Deployment(lambda o: FakeRuntime(boot_error=RuntimeError("no serial")))
    await d.deploy(req(tmp_path)); await wait_until(lambda: d.state is DeployState.FAILED)
    assert "no serial" in d.error
    await d.release(); assert d.state is DeployState.IDLE

async def test_second_deploy_is_busy(tmp_path):
    d = Deployment(lambda o: FakeRuntime()); await d.deploy(req(tmp_path))
    with pytest.raises(DeploymentBusy): await d.deploy(req(tmp_path))
    await d.shutdown(timeout=5)

async def test_release_during_boot_runs_after_boot(tmp_path):
    gate = threading.Event(); fake = FakeRuntime(boot_gate=gate); d = Deployment(lambda o: fake)
    await d.deploy(req(tmp_path)); await wait_until(lambda: "boot" in fake.calls)
    await d.release()
    assert d.state is DeployState.RELEASING and d.release_pending
    gate.set(); await wait_until(lambda: d.state is DeployState.IDLE)
    assert fake.calls[-1] == "release:success"

async def test_redeploy_after_release(tmp_path):
    d = Deployment(lambda o: FakeRuntime())
    for _ in range(2):
        await d.deploy(req(tmp_path)); await wait_until(lambda: d.state is DeployState.READY)
        await d.release()
    assert d.state is DeployState.IDLE

async def test_options_and_payload_passed(tmp_path):
    seen = {}; fake = FakeRuntime()
    d = Deployment(lambda o: (seen.setdefault("o", o), fake)[1])
    r = req(tmp_path, skip_boot=True, plugin_args={"ldap_credentials": "u;p"})
    await d.deploy(r); await wait_until(lambda: d.state is DeployState.READY)
    assert seen["o"].board_name == "b1" and seen["o"].skip_boot
    assert seen["o"].plugin_args == {"ldap_credentials": "u;p"}
    assert fake.payload == {"inventory": r.inventory, "env": r.env}
    await d.release()

async def test_capture_collects_framework_log(tmp_path):
    d = Deployment(lambda o: FakeRuntime(log_on_boot="booting board"))   # logs via logging.getLogger("boardfarm3.x")
    await d.deploy(req(tmp_path)); await wait_until(lambda: d.state is DeployState.READY)
    events, _ = d.log.read(0)
    assert any("booting board" in e.line for e in events)
    await d.release()

async def test_shutdown_times_out_when_boot_hangs(tmp_path):
    gate = threading.Event(); d = Deployment(lambda o: FakeRuntime(boot_gate=gate))
    await d.deploy(req(tmp_path))
    assert await d.shutdown(timeout=0.3) != []
    gate.set()
```

- [ ] **Step 2: Run to see them fail** — `pytest tests/test_deployment.py -q`.
- [ ] **Step 3: Implement `deployment.py`.**
- [ ] **Step 4: Run** — `pytest tests/test_deployment.py -q` → `8 passed`; then the whole suite `pytest -q`.
- [ ] **Step 5: Commit** — `feat(ui): add in-process deployment engine`.

---

### Task 8: App state, shell, theme, CLI, Home and Settings pages

**Files:**
- Create: `boardfarm_ui/boardfarm_ui/state.py`, `app.py`, `cli.py`, `__main__.py`, `pages/__init__.py`, `pages/home.py`, `pages/settings.py`
- Create: `boardfarm_ui/boardfarm_ui/static/theme.css`, `static/fonts/*.woff2` + `static/fonts/LICENSE-*.txt`
- Test: `boardfarm_ui/tests/ui_main.py`, `boardfarm_ui/tests/test_app.py`, `boardfarm_ui/tests/test_cli.py`

**Interfaces:**
- Consumes: Tasks 1–7.
- Produces:
  - `state.py`: `@dataclass class AppState: settings: Settings; settings_file: Path; results_dir: Path; store: InventoryStore; deployment: Deployment; executor: TestRunExecutor; runners: dict[str, TestRunner]`; methods `save() -> None`, `async shutdown() -> None` (stop active run, then `deployment.shutdown()`); module functions `init_state(*, results_dir: Path | None = None, inventories: list[Path] = (), envs: list[Path] = ()) -> AppState` (loads settings, re-adds remembered files collecting errors into `store.errors`, adds CLI files and remembers them) and `get_state() -> AppState`.
  - `app.py`: `build_app(state: AppState) -> None` (adds static files at `/static`, results at `/results-files`, registers pages, `app.on_shutdown(state.shutdown)`); `@contextmanager frame(active: str)` (page shell: top dock with Home / Inventory & Environments / Interact / Run Tests / Results / Settings, status pill `"<board> · <state>"` or `"no deployment"` refreshed by a 1 s `ui.timer`); `apply_theme(theme: str) -> None`.
  - `cli.py`: `parse_args(argv: list[str] | None) -> argparse.Namespace` (`--native`, `--host` default `127.0.0.1`, `--port` default `8080`, `--results-dir`, `--inventory` (append), `--env` (append), `--no-browser`); `create(argv: list[str] | None = None) -> AppState` (init_state + build_app, no `ui.run`); `main(argv=None) -> None` (`create` then `ui.run(host=, port=, native=, show=not no_browser, reload=False, title="boardfarm", window_size=(1400, 900) if native else None)`; with `--native` and pywebview missing: print `pip install "boardfarm-ui[native]"` and `sudo apt install gir1.2-webkit2-4.1`, exit 2).
  - Page routes (constants in `pages/__init__.py`): `HOME="/"`, `INVENTORY="/inventory"`, `INTERACT="/interact"`, `TERMINAL="/interact/terminal/{device}/{console}"`, `SHELL="/interact/shell"`, `RUN="/run"`, `RESULTS="/results"`, `RESULT="/results/{run_id}"`, `SETTINGS="/settings"`.

Look and feel:
- `theme.css`: copy the `:root`, `[data-theme="blueprint"]`, `[data-theme="evergreen"]` token blocks verbatim from `boardfarm-studio/boardfarm_frontend/src/index.css` lines 19–308 (drop the `@layer base` wrapper), and `.text-brand`, `.glow-accent`, `.v3-card`, `.console-panel`, `.btn-primary`, `.btn-secondary`, `.animate-enter` from lines 367–490 (as plain CSS, no `@apply`). Add `@font-face` rules for the vendored fonts, `body { background: rgb(var(--bg)); color: rgb(var(--foreground)); font-family: Inter, system-ui, sans-serif }`, headings in Space Grotesk, `.q-card` → `.v3-card` look, `.bg-primary`/`.text-primary` → `rgb(var(--accent))`.
- Fonts: in the scratchpad run `npm pack @fontsource/inter@5 @fontsource/space-grotesk@5 @fontsource/jetbrains-mono@5`, extract, copy the `files/*-latin-{400,500,600,700}-normal.woff2` that exist and each package's `LICENSE` (as `LICENSE-<family>.txt`) into `static/fonts/`.
- `apply_theme`: `ui.dark_mode(theme == "classic")` and `ui.run_javascript(f"document.documentElement.dataset.theme = {json.dumps('' if theme == 'classic' else theme)}")`; called from `frame()` for every page.
- Home: three large tiles (`Inventory & Environments`, `Interact`, `Run Tests`) linking to their routes, then three cards: loaded files (`N inventories · M environments`), deployment (`<board> · <state>` or `No deployment`), last run (first entry of `list_runs(state.results_dir)`: `<outcome> · <board>`, or `No runs yet`).
- Settings: theme select (`classic`/`blueprint`/`evergreen`), results dir input, default test dir input, "Forget remembered files" button; every change → `state.save()`.

`tests/ui_main.py`: `from boardfarm_ui.cli import create; create(["--results-dir", os.environ["BOARDFARM_UI_TEST_RESULTS"]]); ui.run()` — `tests/conftest.py` gains an autouse fixture setting `BOARDFARM_UI_TEST_RESULTS` to `tmp_path / "results"`.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_cli.py
def test_parse_defaults():
    a = parse_args([])
    assert (a.host, a.port, a.native, a.no_browser) == ("127.0.0.1", 8080, False, False)
def test_parse_multiple_files():
    a = parse_args(["--inventory", "a.json", "--inventory", "b.json", "--env", "e.json"])
    assert a.inventory == ["a.json", "b.json"] and a.env == ["e.json"]

# tests/test_app.py
async def test_home_shows_tiles(user):
    await user.open("/")
    for text in ("Inventory & Environments", "Interact", "Run Tests", "No deployment", "No runs yet"):
        await user.should_see(text)

async def test_settings_theme_persists(user):
    await user.open("/settings")
    user.find(ui.select).click(); user.find("evergreen").click()   # select theme
    assert load_settings(settings_path()).theme == "evergreen"

async def test_nav_reaches_every_page(user):
    for route, text in [("/inventory", "Add inventory"), ("/interact", "Deploy"),
                        ("/run", "Collect"), ("/results", "Runs"), ("/settings", "Theme")]:
        await user.open(route); await user.should_see(text)
```
(The last test fails for pages not yet built; Tasks 9–12 make it pass page by page. For this task, add placeholder pages showing the expected heading text, which the later tasks replace.)

- [ ] **Step 2: Run to see them fail** — `pytest tests/test_cli.py tests/test_app.py -q`.
- [ ] **Step 3: Vendor fonts, write `theme.css`, implement `state.py`, `app.py`, `cli.py`, `__main__.py`, Home, Settings and placeholder pages.**
- [ ] **Step 4: Run** — `pytest -q` → all pass.
- [ ] **Step 5: Manual look check** — `boardfarm-ui --no-browser` and open `http://127.0.0.1:8080` — Expected: dark studio look (bg `#080A0F`, indigo accent `#7C8CFF`, Inter/Space Grotesk fonts, no network requests in devtools); switching to blueprint/evergreen in Settings turns the page light.
- [ ] **Step 6: Commit** — `feat(ui): add app shell, theme, CLI, home and settings pages`.

---

### Task 9: Inventory & Environments page

**Files:**
- Create: `boardfarm_ui/boardfarm_ui/widgets/file_picker.py`, `boardfarm_ui/boardfarm_ui/pages/inventory.py`
- Test: `boardfarm_ui/tests/test_page_inventory.py`

**Interfaces:**
- Consumes: `AppState.store`, `AppState.settings`, `AppState.save()`.
- Produces: `class LocalFilePicker(ui.dialog)`: `__init__(self, start_dir: Path, *, suffix: str = ".json", pick_dir: bool = False)`; awaiting it returns `Path | None`. Server-side directory listing (`..` row, dirs first, then files with the suffix); double-click enters a dir / picks a file; "Select this folder" button when `pick_dir=True`. (Reused by Task 11.)

Page content: two sections.
- **Inventories**: path input (placeholder `Path to inventory.json`) + `Add inventory` button + `Browse…` (picker) + `Reload from disk`. File list with a remove button and any error text in `--danger`. Boards table (`ui.table`): Board, Source file, Location, Devices (comma list of `name (type)`), Status (`ok` or `conflict` chip). Row expand shows `store.board_devices(name)` as a table (name, type, connection_type).
- **Environments**: same controls with path input placeholder `Path to env.json` and button `Add environment`; selecting an env shows its JSON in `ui.code(language="json")` (read-only).
- Every add/remove updates `settings.inventories` / `settings.envs` and calls `state.save()`. `ConfigFileError` → `ui.notify(<reason>, type="negative")`.

- [ ] **Step 1: Write the failing tests**

```python
async def test_add_inventory_by_path_shows_board(user, example_inv):
    await user.open("/inventory")
    user.find("Path to inventory.json").type(str(example_inv)); user.find("Add inventory").click()
    await user.should_see("prplos-docker-1")
    assert str(example_inv.resolve()) in load_settings(settings_path()).inventories

async def test_conflict_is_shown(user, example_inv, tmp_path):
    other = tmp_path / "copy.json"; other.write_text(example_inv.read_text())
    get_state().store.add_inventory(example_inv); get_state().store.add_inventory(other)
    await user.open("/inventory"); await user.should_see("conflict")

async def test_bad_file_notifies(user, tmp_path):
    bad = tmp_path / "bad.json"; bad.write_text("{")
    await user.open("/inventory")
    user.find("Path to inventory.json").type(str(bad)); user.find("Add inventory").click()
    await user.should_see("bad.json")   # error notification names the file

async def test_env_json_viewer(user, example_env):
    get_state().store.add_env(example_env)
    await user.open("/inventory"); user.find(example_env.name).click()
    await user.should_see("environment_def")
```
(Fixtures `example_inv`/`example_env` are in `tests/conftest.py` since Task 2.)

- [ ] **Step 2: Run to see them fail** — `pytest tests/test_page_inventory.py -q`.
- [ ] **Step 3: Implement the picker and the page.**
- [ ] **Step 4: Run** — `pytest -q` → all pass.
- [ ] **Step 5: Commit** — `feat(ui): add inventory and environments page`.

---

### Task 10: Interact page (deploy, boot log, terminals, Python shell)

**Files:**
- Create: `boardfarm_ui/boardfarm_ui/widgets/terminal.py`, `boardfarm_ui/boardfarm_ui/pages/interact.py`
- Test: `boardfarm_ui/tests/test_page_interact.py`

**Interfaces:**
- Consumes: `AppState.deployment` (`deploy`, `release`, `state`, `error`, `log.read(cursor)`, `devices()`, `consoles.list_consoles/get`, `shell()`, `add_marker`), `AppState.store.selectable_boards()/inventory_payload()/env_data()`, `AppState.executor.active`.
- Produces: `terminal_view(bridge: ConsoleBridge | ShellBridge, *, controllable: bool = True) -> ui.xterm` — creates `ui.xterm` (theme from `--console-*` tokens), writes the scrollback snapshot, then a background task pumps the subscriber queue into `xterm.write`; unsubscribes on `client.on_disconnect`. `on_data` → `bridge.send`. For `ConsoleBridge`: toolbar with mode chip (`view` / `control`) and `Take control` / `Release control` buttons (`ControlRefused` → notify with its reason). For `ShellBridge`: `Open shell` / `Close shell` and `Interrupt` buttons; `on_resize` → `bridge.resize`.

Page layout:
- **Deploy form** (shown when `IDLE`): board select (`selectable_boards()`, default `settings.last_board` if still selectable, else the first board), env select (default `settings.last_env` if still loaded, else the first env), switches `Skip boot`, `Skip contingency checks`, `Legacy`, inputs `Ignore devices` (comma list), `Plugin args` (one `key=value` per line → dict; malformed line → notify, no deploy). `Deploy` button: refused with notify `"A test run is active"` if `executor.active`; else builds `DeployRequest(board, inventory=store.inventory_payload(board), env=store.env_data(env), env_path=str(env), console_log_dir=results_dir / "interact" / f"{timestamp}-{safe board}" / "console-logs", ...)`, saves last board/env, `await deployment.deploy(req)`; `RedeployUnavailable` → notify `"Restart boardfarm-ui to deploy again"`.
- **Status bar**: state chip (`booting` running color, `ready` ok, `failed` danger, `releasing` warning; plus "releasing after current step" text when `release_pending`), board name, `Add marker` (input dialog, default `---`), `Release board` button.
- **Boot log**: `ui.log` fed by a 0.5 s `ui.timer` reading `deployment.log.read(cursor)`; on page load reads from 0 so a reopened page shows everything so far.
- **Failed**: traceback in a collapsible `ui.code`.
- **Devices** (when `READY` or `FAILED`): table of `devices()`; per console from `list_consoles` a tab with `terminal_view(consoles.get(...))` and a "pop out" link to `TERMINAL` route (opens in a new tab). A `Python shell` tab with `terminal_view(deployment.shell())`; a banner `"Python shell is open — terminals are view-only"` while the shell is open.
- `TERMINAL` and `SHELL` routes render only the terminal view full-screen (redirect to `/interact` with a notify if not deployed).

- [ ] **Step 1: Write the failing tests** (state's deployment replaced with `Deployment(lambda o: FakeRuntime(...))`; `FakeRuntime` from `tests/fakes.py`)

```python
async def test_deploy_and_release(user, loaded_store):
    get_state().deployment = Deployment(lambda o: FakeRuntime())
    await user.open("/interact"); user.find("Deploy").click()
    await user.should_see("ready"); user.find("Release board").click()
    await user.should_see("Deploy")

async def test_failed_boot_shows_traceback(user, loaded_store):
    get_state().deployment = Deployment(lambda o: FakeRuntime(boot_error=RuntimeError("no serial")))
    await user.open("/interact"); user.find("Deploy").click()
    await user.should_see("failed"); await user.should_see("no serial")

async def test_interact_reattaches_during_boot(user, loaded_store):
    gate = threading.Event()
    get_state().deployment = Deployment(lambda o: FakeRuntime(boot_gate=gate, log_on_boot="flashing image"))
    await user.open("/interact"); user.find("Deploy").click(); await user.should_see("booting")
    await user.open("/"); await user.open("/interact")
    await user.should_see("booting"); await user.should_see("flashing image")
    gate.set(); await user.should_see("ready")

async def test_deploy_refused_while_run_active(user, loaded_store):
    get_state().executor.active = object()   # sentinel
    await user.open("/interact"); user.find("Deploy").click()
    await user.should_see("A test run is active")

async def test_bad_plugin_args_rejected(user, loaded_store):
    await user.open("/interact")
    user.find("Plugin args").type("not-a-pair"); user.find("Deploy").click()
    await user.should_see("key=value")
```
(`loaded_store` fixture adds the example inventory and env to `get_state().store`.)

- [ ] **Step 2: Run to see them fail** — `pytest tests/test_page_interact.py -q`.
- [ ] **Step 3: Implement `widgets/terminal.py` and `pages/interact.py`.**
- [ ] **Step 4: Run** — `pytest -q` → all pass.
- [ ] **Step 5: Manual terminal check** with a local fake board: an inventory whose board device is `{"name": "board", "type": "bf_cpe", "connection_type": "local_cmd", "conn_cmd": ["bash"]}` (or any reachable lab board) and `Skip boot` on. Expected: console tab streams output after `Take control`, typing works, pop-out tab mirrors it, opening the Python shell makes terminals view-only, `board` is defined in the shell, `Release` returns to the form and the console process is gone (`pgrep -f` shows nothing).
- [ ] **Step 6: Commit** — `feat(ui): add interact page with terminals and python shell`.

---

### Task 11: Run Tests page

**Files:**
- Create: `boardfarm_ui/boardfarm_ui/pages/run_tests.py`
- Test: `boardfarm_ui/tests/test_page_run.py`

**Interfaces:**
- Consumes: `AppState.runners`, `AppState.executor` (`start`, `stop`, `active`, `last`, line listeners), `runs.test_states`, `LocalFilePicker(pick_dir=True)`, `AppState.deployment` (`state`, `release`), store selections.

Page layout:
- **Suite**: test dir input + `Browse…` (default `settings.test_dir`, saved on change); runner radio built from `state.runners` — each runner with `availability()` not `None` is disabled and shows that text as a caption; `Collect` button → `run.io_bound(runner.collect, dir)` → tree (`ui.tree` with tick boxes: file → test node ids), `Select all` / `Select none`, filter input; `CollectError` → its message in a `ui.code` block.
- **Target**: board select, env select (same defaults as the Interact form), `Skip boot` switch, `Extra pytest args` input (split with `shlex.split`), `Boardfarm test names` input.
- **Launch**: if `deployment.state` is not `IDLE`, a dialog `"Board <b> is deployed in Interact. Release it and run?"` with `Release and run` / `Cancel`; on confirm `await deployment.release()` then start. Selected file nodes pass the file path; selected test nodes pass node ids; nothing selected → whole suite. `RunBusy`/`RunStartError` → notify.
- **Live** (while `executor.active`, and also re-shown on reopening the page): elapsed time, counts, per-test table from `test_states(run_dir / "progress.jsonl")` refreshed by a 1 s timer, `ui.log` of output (the deque first, then the line listener), `Stop` button → `executor.stop()`. When finished: outcome chip and a link to `/results/<run_id>`.

- [ ] **Step 1: Write the failing tests** (`FakeRunner` from `tests/fakes.py`; give it a `collect` returning fixed items)

```python
async def test_robot_shown_disabled(user):
    await user.open("/run"); await user.should_see("not available yet")

async def test_collect_real_suite_lists_tests(user, tmp_path):
    suite = tmp_path / "suite"; suite.mkdir()
    (suite / "test_a.py").write_text("def test_one(): pass\n")
    await user.open("/run"); user.find("Test directory").type(str(suite))
    user.find("Collect").click(); await user.should_see("test_one")

async def test_launch_streams_and_links_result(user, loaded_store, tmp_path):
    get_state().runners["pytest"] = FakeRunner("print('hello from run')")
    get_state().executor = TestRunExecutor(get_state().results_dir, get_state().runners)
    await user.open("/run"); user.find("Test directory").type(str(tmp_path)); user.find("Launch").click()
    await user.should_see("hello from run"); await user.should_see("passed")

async def test_launch_while_deployed_asks_to_release(user, loaded_store, tmp_path):
    st = get_state(); st.deployment = Deployment(lambda o: FakeRuntime())
    await st.deployment.deploy(fake_deploy_request(tmp_path))
    st.runners["pytest"] = FakeRunner("pass")
    st.executor = TestRunExecutor(st.results_dir, st.runners)
    await user.open("/run"); user.find("Test directory").type(str(tmp_path)); user.find("Launch").click()
    await user.should_see("Release and run"); user.find("Release and run").click()
    await user.should_see("passed"); assert st.deployment.state is DeployState.IDLE
```

- [ ] **Step 2: Run to see them fail** — `pytest tests/test_page_run.py -q`.
- [ ] **Step 3: Implement `pages/run_tests.py`.**
- [ ] **Step 4: Run** — `pytest -q` → all pass.
- [ ] **Step 5: Commit** — `feat(ui): add run tests page`.

---

### Task 12: Results page

**Files:**
- Create: `boardfarm_ui/boardfarm_ui/pages/results.py`
- Test: `boardfarm_ui/tests/test_page_results.py`

**Interfaces:**
- Consumes: `runs.list_runs`, `read_record`, `junit_cases`, `delete_run`; static mount `/results-files` → `state.results_dir` (Task 8).

Page content:
- `/results`: heading `Runs`; table (Date, Runner, Board, Test dir, Outcome chip, Passed/Failed/Error/Skipped) from `list_runs`; empty state `No runs yet`; row click → `/results/<run_id>`; `Refresh` button.
- `/results/<run_id>`: header (board, runner, dates, outcome, counts, the exact selected tests/args), per-test table from `junit_cases`, collapsible `stdout.log` (last 2000 lines in `ui.log`), `console-logs/` file list with each file viewable in a dialog, `Open HTML report` link → `/results-files/<run_id>/report.html` (`new_tab=True`, shown only if the file exists), `Delete run` with a confirm dialog whose button is `Confirm delete` → back to `/results`. Unknown run id → `Run not found` and a link back.

- [ ] **Step 1: Write the failing tests**

```python
async def test_lists_runs_and_opens_detail(user):
    d = make_run(get_state().results_dir, board="b1", outcome="failed",
                 junit='<testsuite><testcase classname="m" name="t_bad"><failure message="x"/></testcase></testsuite>')
    await user.open("/results"); await user.should_see("b1"); await user.should_see("failed")
    await user.open(f"/results/{d.name}"); await user.should_see("t_bad")

async def test_corrupt_run_is_skipped(user):
    make_run(get_state().results_dir, board="good")
    bad = get_state().results_dir / "bad"; bad.mkdir(); (bad / "run.json").write_text("{")
    await user.open("/results"); await user.should_see("good")

async def test_unknown_run(user):
    await user.open("/results/nope"); await user.should_see("Run not found")

async def test_delete_run(user):
    d = make_run(get_state().results_dir, board="b2")
    await user.open(f"/results/{d.name}"); user.find("Delete run").click(); user.find("Confirm delete").click()
    assert not d.exists()
```
(`make_run` helper in `tests/fakes.py` writes `run.json` via `write_record` and optional `junit.xml`.)

- [ ] **Step 2: Run to see them fail** — `pytest tests/test_page_results.py -q`.
- [ ] **Step 3: Implement `pages/results.py`.**
- [ ] **Step 4: Run** — `pytest -q` → all pass.
- [ ] **Step 5: Commit** — `feat(ui): add results page`.

---

### Task 13: README, native mode, end-to-end verification

**Files:**
- Modify: `boardfarm_ui/README.md`
- Create: `boardfarm_ui/boardfarm-ui.desktop` (example launcher: `Exec=boardfarm-ui --native`, `Terminal=false`, `Categories=Development;`)

README sections: what it is / is not; install (venv line from Global Constraints, plus "install your device plugins, e.g. boardfarm-docsis, into the same venv"); run in browser; run on a lab host via `ssh -L 8080:localhost:8080 <host>` then `boardfarm-ui --no-browser`; native mode (`pip install "boardfarm-ui[native]"`, `sudo apt install gir1.2-webkit2-4.1`, Wayland/NVIDIA hint `WEBKIT_DISABLE_DMABUF_RENDERER=1`, `.desktop` install to `~/.local/share/applications/`); where settings and results live; interact vs run rule; robot not yet available.

- [ ] **Step 1: Write the README and `.desktop` file.**
- [ ] **Step 2: Full suite** — `pytest -q` in `boardfarm_ui/` → all pass.
- [ ] **Step 3: boardfarm untouched** — `git diff --stat master -- boardfarm3 control unittests` → empty; and `cd .. && pytest unittests/api -q -p no:randomly` in `boardfarm/` → same pass count as on `master`.
- [ ] **Step 4: Manual E2E (browser)** — `boardfarm-ui --inventory boardfarm3/configs/boardfarm_config_example.json --env boardfarm3/configs/boardfarm_env_example.json`. Expected: Inventory shows `prplos-docker-1`; Interact deploy with Skip boot against a reachable board (or the `bash` fake from Task 10) reaches `ready`, console works, shell works, Release → idle; Run Tests on a small suite starts, Stop mid-run → `cancelled` in Results; a completed run opens its HTML report; Ctrl+C on the CLI with a deployment active exits within 120 s and logs the release.
- [ ] **Step 5: Manual E2E (native)** — `boardfarm-ui --native` on Ubuntu 24.04 (Wayland). Expected: window opens with the same UI; closing the window ends the process and releases devices.
- [ ] **Step 6: Commit** — `docs(ui): add README, desktop launcher and usage notes`.
