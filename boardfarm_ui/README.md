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
boardfarm-ui \
  --inventory boardfarm3/configs/boardfarm_config_example.json \
  --env boardfarm3/configs/boardfarm_env_example.json
```

This opens a browser tab at <http://127.0.0.1:8080>.

Options:

| Flag | Meaning |
| --- | --- |
| `--inventory FILE` | inventory file to load (repeatable) |
| `--env FILE` | environment file to load (repeatable) |
| `--results-dir DIR` | results directory (default: from Settings) |
| `--host ADDR` / `--port N` | bind address and port (default `127.0.0.1:8080`) |
| `--no-browser` | do not open a browser tab |
| `--native` | open in a native window (see below) |

Pages: Inventory (load and reload files, list boards and environments),
Interact (deploy a board, boot log, consoles, Python shell, release), Run
Tests (collect, select and launch tests, Stop), Results (past runs, HTML
report, junit results, console logs, delete) and Settings (theme, results
directory, test directory).

## Run on a lab host

On the lab host:

```bash
boardfarm-ui --no-browser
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

## Settings and results

- Settings: `$BOARDFARM_UI_CONFIG_DIR/settings.json`, else
  `$XDG_CONFIG_HOME/boardfarm_ui/settings.json`, else
  `~/.config/boardfarm_ui/settings.json`. A corrupt file is copied to
  `settings.json.bak` and defaults are used.
- Themes: `classic` (dark, default), `blueprint`, `evergreen` (light).
- Results: `./results` by default, resolved against the directory you launched
  from. Each run is a directory named `<YYYYMMDD-HHMMSS>-<board>` holding
  `run.json`, `stdout.log`, `junit.xml`, the HTML report and console logs.
  Changing the results directory in Settings needs a restart; `--results-dir`
  overrides it for that launch.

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
