"""Command-line entry point: ``boardfarm-ui``."""

from __future__ import annotations

import argparse
import importlib.util
import sys
from pathlib import Path

from nicegui import ui

from boardfarm_ui.app import build_app
from boardfarm_ui.config_ui import ConfigError, UiConfig, empty_config, load_config
from boardfarm_ui.state import AppState, init_state


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    """Parse command-line arguments (``None`` reads ``sys.argv``)."""
    parser = argparse.ArgumentParser(prog="boardfarm-ui", description="Local UI for boardfarm")
    parser.add_argument("--config", help="lab setup file (YAML) to start from")
    parser.add_argument("--native", action="store_true", help="open in a native window")
    parser.add_argument(
        "--host", default="127.0.0.1", help="address to bind (default: %(default)s)"
    )
    parser.add_argument(
        "--port", type=int, default=8080, help="port to bind (default: %(default)s)"
    )
    parser.add_argument("--results-dir", help="results directory (default: from the config)")
    parser.add_argument(
        "--inventory", action="append", default=[], help="inventory file to add (repeatable)"
    )
    parser.add_argument(
        "--env", action="append", default=[], help="environment file to add (repeatable)"
    )
    parser.add_argument("--no-browser", action="store_true", help="do not open a browser tab")
    return parser.parse_args(argv)


def _warn(message: str) -> None:
    print(f"warning: {message}", file=sys.stderr)


def resolve_config(args: argparse.Namespace) -> UiConfig:
    """Load ``--config`` (exit 2 with a message when invalid) or start empty."""
    if not args.config:
        _warn("no --config given; starting with an empty configuration")
        return empty_config()
    try:
        config = load_config(Path(args.config))
    except ConfigError as exc:
        print(f"error: {args.config}: {exc}", file=sys.stderr)
        sys.exit(2)
    for message in config.warnings:
        _warn(message)
    return config


def _warn_missing_defaults(state: AppState) -> None:
    board, env = state.settings.last_board, state.settings.last_env
    if board and board not in state.store.selectable_boards():
        _warn(f"default-board '{board}' is not in the loaded inventories")
    if env and Path(env) not in state.store.envs:
        _warn(f"default-env '{env}' is not loaded")


def create(argv: list[str] | None = None) -> AppState:
    """Build the state and register the app, without starting the server."""
    args = parse_args(argv)
    state = init_state(
        resolve_config(args),
        results_dir=Path(args.results_dir) if args.results_dir else None,
        inventories=[Path(p) for p in args.inventory],
        envs=[Path(p) for p in args.env],
    )
    state.native = args.native
    _warn_missing_defaults(state)
    build_app(state)
    return state


def main(argv: list[str] | None = None) -> None:
    """Run the UI server."""
    args = parse_args(argv)
    if args.native and importlib.util.find_spec("webview") is None:
        print(
            "Native mode needs pywebview:\n"
            '  pip install "boardfarm-ui[native]"\n'
            "  sudo apt install gir1.2-webkit2-4.1",
            file=sys.stderr,
        )
        sys.exit(2)
    create(argv)
    try:
        ui.run(
            host=args.host,
            port=args.port,
            native=args.native,
            show=not args.no_browser,
            reload=False,
            title="boardfarm",
            window_size=(1400, 900) if args.native else None,
        )
    except KeyboardInterrupt:
        # uvicorn re-raises Ctrl-C after its (complete) graceful shutdown.
        pass
