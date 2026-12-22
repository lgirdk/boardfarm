# boardfarm-ui

A local web UI for boardfarm, built with NiceGUI 4.1. Load inventory and
environment files, deploy a board, interact with its devices (consoles and a
Python shell) and run pytest suites against it, then browse the results.

## What it is and is not

- It is a single-user tool for boardfarm developers, run on your own machine
  or on a lab host.
- It binds to `127.0.0.1:8080` by default. There is no authentication, no
  lockable resources and no REST API. Do not expose it to an untrusted network.
- One deployment and one test run at a time.
- It does not change boardfarm itself; it uses the installed `boardfarm3`.

## Install (Ubuntu 24.04)

Python 3.11 or newer. From `simple_ui/`:

```bash
python3 -m venv ~/.venvs/boardfarm-ui && . ~/.venvs/boardfarm-ui/bin/activate \
  && pip install -e boardfarm[api] -e pytest-boardfarm -e "boardfarm/boardfarm_ui[dev]"
```

Install your device plugins, e.g. `boardfarm-docsis`, into the same venv, so
that their device types are available when a board is deployed.

## Run in the browser

```bash
boardfarm-ui --config lab-ams.yaml
```

This opens a browser tab at <http://127.0.0.1:8080>. The config file describes
a lab setup (see [Config files](#config-files)). Without `--config` the UI
starts with an empty configuration and prints:

```
warning: no --config given; starting with an empty configuration
```

Options:

| Flag | Meaning |
| --- | --- |
| `--config FILE` | lab setup file (YAML) to start from |
| `--inventory FILE` | inventory file to add for this session (repeatable) |
| `--env FILE` | environment file to add for this session (repeatable) |
| `--results-dir DIR` | results directory (overrides the config) |
| `--host ADDR` / `--port N` | bind address and port (default `127.0.0.1:8080`) |
| `--no-browser` | do not open a browser tab |
| `--native` | open in a native window (see below) |

Pages: Inventory (load and reload files, list boards and environments, skipped
and missing files), Interact (deploy a board, boot log, consoles, Python shell,
release), Run Tests (collect, select and launch tests, Stop), Results (past
runs, HTML report, junit results, console logs, delete) and Settings (theme,
results directory, test directory, Save as config file).

## Config files

A config file is YAML; every key is optional:

```yaml
# lab-ams.yaml
inventory-config: inventories/            # file, folder, or list of files/folders
env-config:                               # same
  - ~/boardfarm3/itc_jsons/
  - extra/env-default.json
exclude:                                  # optional: files to skip from the folders above
  - ~/boardfarm3/itc_jsons/old_env.json
results-dir: ./results
test-dir: ~/boardfarm-tests/suite
default-board: F3896LG-DESK-ITC-1
default-env: ~/boardfarm3/itc_jsons/env_2_7p.json
theme: classic                            # classic | blueprint | evergreen
plugin-args:                              # pre-fill of the Interact "Plugin args" field
  ldap_credentials: "user;pass"
```

- Relative paths resolve against the config file's folder, so a lab's config
  and its JSON files can live together; `~` is expanded.
- A folder contributes every `*.json` directly inside it. Folders may mix file
  kinds: from an `env-config` folder only files with an `environment_def`
  object are loaded, from an `inventory-config` folder only files with at
  least one board. Other files are listed on the Inventory page as skipped,
  with the reason. A file named explicitly is always loaded.
- Entries that don't exist are listed on the Inventory page as "not found".
- `exclude` removes files the folders would bring in; a file named explicitly
  (in the config, with `--inventory`/`--env`, or added in the UI) still loads.
- Without `results-dir`, results go to `./results` under the directory you
  launched from. `--results-dir` overrides the config; `--inventory` and
  `--env` add files on top of it.
- `default-board` / `default-env` preselect the board and environment on
  Interact and Run Tests; if one isn't loaded, a warning is printed and the
  first available is used.
- An unknown key prints `warning: unknown key '<key>' ignored`.
- A missing or invalid config (not YAML, not a mapping, a key with the wrong
  type, an unknown theme) prints `error: <file>: <problem>` and exits with
  status 2.

Nothing is remembered between launches: files added or removed, the theme,
folders and the last board/environment last for the session only. To keep a
setup, use **Settings → Save as config file…**: it writes the current session
(folders stay folders, removed folder files go under `exclude`, paths under the
new file's folder are written relative to it), asks before overwriting, and
tells you the `--config` command to use next time.

## Run on a lab host

On the lab host:

```bash
boardfarm-ui --config lab-ams.yaml --no-browser
```

On your workstation:

```bash
ssh -L 8080:localhost:8080 <host>
```

Then open <http://localhost:8080>. Keep the default `127.0.0.1` bind.

## Native mode

```bash
pip install "boardfarm-ui[native]"
sudo apt install gir1.2-webkit2-4.1
boardfarm-ui --native
```

Without pywebview, `--native` prints these hints and exits with status 2.
On Wayland with an NVIDIA GPU, a blank window can be fixed with:

```bash
WEBKIT_DISABLE_DMABUF_RENDERER=1 boardfarm-ui --native
```

To get a launcher in your application menu, install the example desktop file
(it runs `boardfarm-ui --native`; it must be on the desktop session's `PATH`,
or edit `Exec=` to the full path of the venv's `boardfarm-ui`):

```bash
cp boardfarm_ui/boardfarm-ui.desktop ~/.local/share/applications/
```

Closing the native window stops any running test (5 s grace, 7 s cap) and
releases the devices (20 s timeout) so the process can exit within NiceGUI's
30 s exit wait. In browser mode, Ctrl+C on the CLI stops a run with a 10 s
grace and waits for the release for up to 120 s.

## Themes and results

- Themes: `classic` (dark, default); `blueprint` and `evergreen` (light).
- Results: each run is a directory named `<YYYYMMDD-HHMMSS>-<board>` holding
  `run.json`, `stdout.log`, `junit.xml`, the HTML report and console logs.
  Changing the results directory in Settings needs a restart.

## Interact and Run are mutually exclusive

A board is either deployed in Interact or used by a test run, never both.
Launch on the Run Tests page, while a board is deployed in Interact, offers
"Release and run". Deploy on the Interact page is refused while a run is
active.

Interact notes:

- Consoles open view-only; press "Take control" to type.
- The Python shell holds all devices while it is open.
- If releasing a device fails, the Interact page shows the devices that may
  still be held.
- Deploying again after a release without restarting is best-effort. If it
  fails, the UI says "Restart boardfarm-ui to deploy again".

## Robot Framework

Robot suites are not available yet (`robotframework-boardfarm` is not
implemented); the runner is listed as unavailable. Only pytest runs.
