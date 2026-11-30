"""Command-line entry point: ``boardfarm-ui``."""

from __future__ import annotations

import argparse
import importlib.util
import sys
from pathlib import Path

from nicegui import ui

from boardfarm_ui.app import build_app
from boardfarm_ui.state import AppState, init_state


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    """Parse command-line arguments (``None`` reads ``sys.argv``)."""
    parser = argparse.ArgumentParser(prog="boardfarm-ui", description="Local UI for boardfarm")
    parser.add_argument("--native", action="store_true", help="open in a native window")
    parser.add_argument(
        "--host", default="127.0.0.1", help="address to bind (default: %(default)s)"
    )
    parser.add_argument(
        "--port", type=int, default=8080, help="port to bind (default: %(default)s)"
    )
    parser.add_argument("--results-dir", help="results directory (default: from settings)")
    parser.add_argument(
        "--inventory", action="append", default=[], help="inventory file to load (repeatable)"
    )
    parser.add_argument(
        "--env", action="append", default=[], help="environment file to load (repeatable)"
    )
    parser.add_argument("--no-browser", action="store_true", help="do not open a browser tab")
    return parser.parse_args(argv)


def create(argv: list[str] | None = None) -> AppState:
    """Build the state and register the app, without starting the server."""
    args = parse_args(argv)
    state = init_state(
        results_dir=Path(args.results_dir) if args.results_dir else None,
        inventories=[Path(p) for p in args.inventory],
        envs=[Path(p) for p in args.env],
    )
    state.native = args.native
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
