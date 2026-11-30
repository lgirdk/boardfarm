# boardfarm_ui — design

> After approval: this document is saved as
> `boardfarm/docs/superpowers/specs/2026-11-30-boardfarm-ui-design.md` (committed only if the user asks),
> then the step-by-step implementation plan is written (superpowers:writing-plans) before any code.
> Size: a project (new package, 6 pages, deployment engine, runner, tests).

## 1. Context / why
boardfarm today is driven from the CLI (`boardfarm --board-name … --inventory-config … --env-config …`
then a rich text menu) or through boardfarm-studio, which is a multi-service platform (portal, control
plane, AI, Jira, auth, lockable resources). Developers need something in between: a **single-user,
local development cockpit** with the studio's modern look, but none of its infrastructure. It runs on
the developer's Ubuntu ≥ 24.04 machine or on a lab host, and talks to boardfarm **in-process**.

## 2. Goals
- Load one or more `inventory.json` files and one or more env json files; browse the boards in them.
- Deploy (boot or skip-boot) one board with one env; watch the boot log live; release it.
- Interact with deployed devices: live console terminals, an in-process Python shell with the
  devices available, a "marker" for console logs.
- Pick a local test directory, pick a runner, select tests, run them against a board, follow progress
  live, stop a run.
- Browse past runs (outcomes, per-test results, HTML report, console logs).
- Runs in a browser (default) **or** as a native desktop window, from the same code.
- Look and feel taken from `boardfarm-studio/boardfarm_frontend/` (dark default, same tokens/fonts).

## 3. Non-goals
Login/users/auth; any security hardening; lockable resources; AI (codegen, log analysis); Jira; UIM;
a REST/HTTP API that we write and maintain; multiple simultaneous deployments; multi-user access;
editing inventory/env files in the UI (v1 is view-only, with "reload from disk");
a working robot runner (v1 ships the runner interface with robot shown but disabled).

## 4. Anti-goals (failure even if it "works")
- The UI freezes while a board boots or a command runs (all boardfarm work must be off the UI loop).
- Devices stay held / consoles stay open after the UI exits or after "Release".
- It grows into "studio-lite": a hand-written API layer, sessions/leases, background services.
- An interact session and a test run fight over the same device consoles.

## 5. Constraints and facts the design rests on
- Ubuntu ≥ 24.04, Python ≥ 3.11 (dev box has 3.13). Wayland is the default session on 24.04.
- `boardfarm3/api/runtime.py` `RuntimeContext` already deploys in-process: `resolve({"inventory",
  "env"})` → `register_devices()` → `boot()` / `boot_blocking()` → `release(status)`.
- **boardfarm, boardfarm-docsis and pytest-boardfarm are NOT modified** (user decision). boardfarm_ui
  imports what is transport-free and copies/adapts what is tied to FastAPI/Starlette WebSockets.
- pexpect consoles are not thread-safe. The existing model (`boardfarm3/api/session.py`) is:
  boardfarm/use-case calls (boot, marker, release) run on one worker (`api/execution.py`
  `ExecutionQueue`); interactive terminals have their own `_Reader`/`_Writer` threads writing to the
  PTY and gain exclusivity via **device holds** (`api/holds.py` `try_hold(device)` + `wait_idle`, after
  which worker jobs on that device are refused); the Python shell (`api/pyshell.py`) runs ptpython on
  its own thread and holds `ALL` while in control (all terminals become view-only).
- `api/session.py` `Session` already holds the reference lifecycle: state machine, `TerminalRegistry`,
  `PyShell`, `ConsoleCapture` (also writes a gz console log) and a carefully ordered release
  (terminals → shell → `cancel_pending` → `release` with `bypass_holds` → uninstall capture →
  `queue.shutdown`). boardfarm_ui reproduces this ordering.
- `DeviceManager` is a process singleton (`lib/device_manager.py`); redeploying in the same process
  requires resetting `_DEVICE_MANAGER_INSTANCE` (the unittests do it in `unittests/api/conftest.py`).
  Real plugins may hold other module-level state, so redeploy is best-effort (see 7.4).
- `lib/boardfarm_config.py` `select_inventory` **mutates** the inventory it is given (pops `location`,
  appends location devices) → deep-copy the merged inventory for every deploy.
- boardfarm reads **one** inventory file + `--board-name`; multiple files must be merged by the UI.
- pytest runs boot their own devices in a **subprocess** (`pytest-boardfarm`), so a test run and an
  interact deployment of the same board cannot coexist.
- `robotframework-boardfarm` is an empty placeholder; robotframework is not installed.
- boardfarm itself is packaged with flit (single top-level package); `boardfarm3_control` shows the
  pattern for a second package in the repo (`control/pyproject.toml`, hatchling, `force-include`).

## 6. Approaches considered
| | Approach | Trade-off |
|---|---|---|
| **A (chosen)** | **NiceGUI, pure Python.** Pages written in Python; handlers call boardfarm directly; same app as browser tab or native window (`ui.run(native=True)`, pywebview). | One language, least code, no API we write, desktop+web free. Studio look is *recreated* with its tokens/fonts, not copied component-for-component. NiceGUI uses FastAPI/uvicorn internally (invisible to us). |
| B | Studio React kit in a pywebview window, JS→Python via `js_api`, no server. | Faithful look, no port; but two languages + npm build, desktop-only, WebKitGTK deps, console streaming via `evaluate_js` is clumsy, can't reuse `api/terminal.py`. |
| C | Studio React kit + thin local Python server reusing `boardfarm3/api` (terminal, pyshell, console). | Maximum reuse; but it is exactly the HTTP/WebSocket layer the user wants to avoid, most moving parts. |

Electron / Tauri rejected: extra runtime (Node / Rust) and still need IPC to Python.
**User chose A**, with both browser and native modes, and "pytest now, robot later".

### Desktop vs web (both supported; browser is the default)
- **Browser** (`boardfarm-ui`): no system deps; works on a remote lab host via `ssh -L 8080:localhost:8080`;
  consoles can open in separate tabs; browser devtools. Closing the tab does **not** stop the
  deployment → explicit Release / Stop buttons, and devices are released on process exit.
- **Native** (`boardfarm-ui --native`): window + launcher icon, closing the window ends the process and
  releases devices. Needs `pip install boardfarm-ui[native]` (pywebview) and
  `sudo apt install gir1.2-webkit2-4.1` (GTK backend) — or the Qt backend. Wayland/NVIDIA WebKit
  rendering glitches may need `WEBKIT_DISABLE_DMABUF_RENDERER=1`; document it.

## 7. The design

### 7.1 Package and launch
```
boardfarm/boardfarm_ui/
  pyproject.toml            # distribution "boardfarm-ui", hatchling; deps: boardfarm3[api], nicegui,
                            #   pytest-boardfarm3 (pytest runner); extra [native]: pywebview
  README.md                 # install, run, native deps, SSH-tunnel usage
  boardfarm_ui/
    __main__.py / cli.py    # entry point `boardfarm-ui`
    app.py                  # NiceGUI setup, theme, shell (header/dock/tabs), page registration
    state.py                # AppState singleton + persisted settings (~/.config/boardfarm_ui/settings.json)
    inventory.py            # load/merge inventories, list boards, load envs
    deployment.py           # wraps RuntimeContext + ExecutionQueue; state machine; release
    consoles.py             # bridges device consoles / python shell to xterm elements
    runners/  base.py  pytest_runner.py  robot_runner.py   # TestRunner interface + impls
    runs.py                 # run directory layout, run.json, listing past runs
    pages/  home.py  inventory.py  interact.py  run_tests.py  results.py  settings.py
    static/ theme.css  fonts/ (vendored woff2: Inter, Space Grotesk, JetBrains Mono)
  tests/
```
CLI: `boardfarm-ui [--native] [--host 127.0.0.1] [--port 8080] [--results-dir DIR]
[--inventory FILE ...] [--env FILE ...] [--no-browser]`. Binds to 127.0.0.1 by default.
Dev install: `pip install -e boardfarm[api] -e pytest-boardfarm -e boardfarm/boardfarm_ui`.

### 7.2 Look and feel
- Copy the colour tokens from `boardfarm-studio/boardfarm_frontend/src/index.css` (`--bg`, `--surface`,
  `--surface-raised`, `--sidebar`, `--border`, `--foreground`, `--muted`, `--faint`, `--accent`
  #7C8CFF, `--highlight`, `--ok`, `--danger`, `--running`, `--warning`, `--console-*`), the card
  radius (16px), `.v3-card` / `.btn-primary` / `.btn-secondary` / `.console-panel` styles into
  `static/theme.css`; apply via `ui.add_head_html`. Restyle Quasar defaults to match.
- Themes: classic dark (default) + the two light themes `blueprint` / `evergreen` from studio, chosen in
  Settings, persisted.
- Fonts vendored (lab hosts may be offline): Inter (body), Space Grotesk (headings), JetBrains Mono (code).
- Shell modelled on studio `src/app/AppShell.tsx`: Home shows three large action tiles
  (**Inventory & Environments**, **Interact**, **Run Tests**) plus status cards; inside a page a top
  dock (Home, page tabs, Results, Settings) and a status pill showing the current deployment
  (board · state). No account pill.
- Icons: Material icons bundled with NiceGUI (lucide not needed).

### 7.3 Pages
**Home** — three action tiles; cards: loaded inventories/envs, current deployment state, last run outcome.

**Inventory & Environments**
- "Add inventory…" / "Add environment…" via a server-side local file picker (paths, not uploads —
  runs need real paths). Recently used files are remembered and auto-reloaded at start.
- Boards table merged from all inventories: board name, source file, location, device names/types.
  Expand a row to see the board's resolved devices.
- Duplicate board name across files → both rows flagged "conflict" and not selectable until one file
  is removed. `locations` dicts are merged the same way.
- Env list; selecting one shows its JSON read-only (`ui.code`/`ui.json_editor` read-only).
- Light validation: JSON parse errors and missing `devices` / `environment_def` shown inline.
  (Wiring `configs/boardfarm_inventory_schema.json` via jsonschema is optional, builder's call.)

**Interact**
- Deploy form: board, env, `skip boot`, `save console logs` (dir under the run/results area),
  `ignore devices`, `skip contingency checks`, free-form plugin args (key=value → `options.plugin_args`,
  e.g. docsis `ldap_credentials`).
- Deploy → state chip `booting` with the live boot log (boardfarm + `pexpect.*` log records captured with
  a logging handler, as in `api/console.py` `ConsoleCapture`) → `ready` or `failed` (error + traceback).
- Ready (and also **failed** — consoles are most useful then, matching `TERMINAL_STATES =
  {"ready","failed"}`): device list (name, type, class). Per device, its interactive consoles
  (`device.get_interactive_consoles()`) open as **xterm terminals** in tabs. Same model as studio:
  a terminal opens in **view** mode (live output, no input); a **Take control** button acquires the
  device hold and enables typing; **Release control** gives it back. Output via reader thread +
  `api/terminal_io.py` `Fanout`; input via a writer thread (adapt `api/terminal.py` `_Reader`/`_Writer`/
  `_ConsoleTerminal` to feed a NiceGUI xterm element instead of a WebSocket). A terminal can be popped
  out to its own browser tab.
- **Python shell** tab: in-process ptpython (adapt `api/pyshell.py`). Opening it in control holds
  `ALL` devices (terminals go view-only, a banner says why); closing it releases them. Namespace:
  existing `build_namespace` gives `device_manager`, `cmdline_args` (+ `devices` with legacy);
  **new**: also bind `boardfarm_config` and each device by name (sanitised to a Python identifier).
  This is how the page "talks to the Python code directly".
- Marker and other worker jobs on a held device are refused by the holds model → the button is
  disabled with a tooltip while a terminal/shell holds that device.
- "Add marker" (writes a marker to console logs, like the CLI `m` option), **Release** button.
- One deployment at a time; Deploy is disabled while one exists.

**Run Tests**
- Test directory (local folder picker, remembered), runner selector: **pytest** | robot (disabled,
  tooltip "not available yet — robotframework-boardfarm not implemented").
- The chosen directory is the **pytest suite root** (where `conftest.py` / `pytest.ini` live); runs use it
  as `cwd` and `--rootdir`. (Decided here; differs from `PytestMode`, which uses the root's parent.)
- "Collect" → `pytest --collect-only -q` subprocess in that dir → node IDs → selectable tree
  (file → test). Select all/none, text filter. Selection is passed to pytest as **node IDs**
  (positional args); whole-file selection passes the file path. An optional "boardfarm test names"
  field maps to `--test-names` for users who select by ID (e.g. `MVX_TST-42920`).
- Board + env (from loaded files), `skip boot`, extra pytest args field.
- Launch: if an interact deployment exists **on any board** a confirm dialog offers "Release and run"
  (v1 simple rule: interact and run are mutually exclusive).
- Live view: per-test table (pending/running/passed/failed/skipped/error) fed by the progress JSONL,
  a streaming stdout log, counts, elapsed time, **Stop** (kills the process group).
- One run at a time.

**Results**
- Lists run directories under the results dir (newest first): date, runner, board, test dir, outcome,
  counts. Detail: per-test outcomes from junit.xml, stdout log, console-logs viewer, "Open HTML report"
  (served as a static file in a new tab). Delete run.

**Settings** — theme, results dir, default test dir, clear remembered files.

### 7.4 Deployment engine (`deployment.py`)
- A local `Deployment` class modelled on `boardfarm3/api/session.py` `Session` (copied/adapted, not
  imported, since `Session` wires WebSocket-serving terminal/shell classes). It **imports** the
  transport-free pieces: `api/runtime.py` `RuntimeContext`/`RuntimeOptions`, `api/execution.py`
  `ExecutionQueue`, `api/holds.py`, `api/console.py` `ConsoleCapture`, `api/terminal_io.py` `Fanout`.
- State: `idle → booting → ready | failed → releasing → idle`, plus `booting → releasing` (see below).
- Payload `{"inventory": deepcopy(merged_inventory), "env": env_json}`; `RuntimeOptions` from the form
  (plugin args → `options.plugin_args`).
- Boot via the execution queue (`boot_blocking`), awaited with an executor so the UI loop never blocks.
- Release follows `Session`'s ordering: close terminals → stop shell → `cancel_pending` →
  `RuntimeContext.release(status)` with holds bypassed → uninstall capture → `queue.shutdown`, then
  reset `device_manager._DEVICE_MANAGER_INSTANCE = None` (private poke, as the unittests do).
- **Release during boot:** a running worker job can't be cancelled. State shows "releasing after current
  step"; release runs as soon as the boot job returns.
- **Exit (Ctrl+C, SIGTERM, window close, `app.on_shutdown`):** release if deployed; wait up to 120 s
  (configurable) for the current job; then log a warning naming the devices that may still be held
  and exit.
- **Redeploy is best-effort:** after reset, a new Deploy is attempted; if registration fails with the
  singleton/plugin-state error, the UI shows "Restart boardfarm-ui to deploy again" instead of a
  traceback.

### 7.5 Test runner interface (`runners/base.py`)
```python
class TestRunner(Protocol):
    name: str                                    # "pytest" | "robot"
    def availability(self) -> str | None: ...    # None = available, else reason shown in UI
    def collect(self, test_dir: Path) -> list[TestItem]: ...
    def build(self, spec: RunSpec, run_dir: Path) -> tuple[list[str], dict[str, str]]: ...  # argv, env
    def progress_events(self, run_dir: Path) -> Iterator[ProgressEvent]: ...
    def final_result(self, run_dir: Path) -> RunResult: ...
```
- **PytestRunner** builds its own argv, copying the flags from `pytest_boardfarm3/api/mode.py`
  `PytestMode.command()` (that method needs a `ModeContext` and `BOARDFARM_PYTEST_ROOT`, so it is not
  called): `python -m pytest -p no:cacheprovider -p pytest_boardfarm3.api.progress --board-name
  --env-config --inventory-config --junitxml --html --self-contained-html --save-console-logs
  --capture=tee-sys --rootdir <suite root> [--skip-boot] [extra args] [node ids | --test-names …]`;
  env `PYTHONUNBUFFERED=1`, `BOARDFARM_RUN_PROGRESS=<run_dir>/progress.jsonl`, `PYTEST_ADDOPTS` and
  `PYTEST_PLUGINS` stripped; cwd = suite root; own process group. It imports `api/results.py`
  (`read_progress`, `junit_counts`) for parsing if importable, else copies them. Lab defaults such as
  `BOARDFARM_PYTEST_RESULTS` are ignored — the UI's results dir is used.
- **RobotRunner** stub: `availability()` returns the reason; nothing else implemented.

### 7.6 Run directory layout (`runs.py`)
`<results-dir>/<YYYYMMDD-HHMMSS>-<board>/`: `run.json` (runner, board, env path, inventory paths, test dir,
selected tests, args, start/end, outcome, counts), `inventory.json` (merged, as used), `env.json`,
`stdout.log`, `progress.jsonl`, `junit.xml`, `report.html`, `console-logs/`.
Default results dir: `./results` relative to the launch directory (matches the existing `results/` folder);
overridable by flag or Settings.

## 8. Left to the builder
- NiceGUI version pin; whether its built-in xterm element is used or a small custom element wrapping
  `@xterm/xterm` + fit addon (vendored, no CDN).
- Exact split of what is imported vs copied from `boardfarm3/api` (rule: import if it has no WebSocket
  coupling; copy and adapt otherwise; never edit boardfarm).
- Server-side file picker implementation; table/tree widgets; exact layout spacing.
- Whether to validate inventories with the bundled JSON schema.
- A `.desktop` launcher file for native mode (nice-to-have, documented in README).

## 9. Verification
- Unit tests (`boardfarm_ui/tests`, pytest): inventory merge + conflict detection; payload/RuntimeOptions
  building; PytestRunner argv/env building; progress/junit parsing into RunResult; run dir listing;
  settings persistence. Use `boardfarm3/configs/*example*.json` as fixtures.
- UI smoke tests with NiceGUI's `nicegui.testing` `User` fixture: each page renders; loading an inventory
  shows boards; conflict flagged; robot shown disabled.
- Deployment engine test with a fake device plugin (pattern from `boardfarm/unittests/api/`) — deploy,
  ready, release, redeploy in the same process; release requested during boot; inventory not mutated
  across two deploys; take/release control and shell-holds-ALL behaviour.
- boardfarm's own unittests are untouched and must still pass (`nox`/pytest in `boardfarm/`).
- Manual end-to-end: `boardfarm-ui --inventory boardfarm3/configs/boardfarm_config_example.json --env
  boardfarm3/configs/boardfarm_env_example.json`; deploy with skip-boot against a reachable board, open a
  console, use the Python shell, release; run a small pytest dir, Stop mid-run, check Results and the HTML
  report; repeat with `--native` on Ubuntu 24.04 (Wayland).
