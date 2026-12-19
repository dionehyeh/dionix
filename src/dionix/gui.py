"""Entrypoint for `dionix-gui`: launches the local beginner GUI without requiring flags."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from .doctor import default_download_dir
from .server import run_web_server


def main(argv: list[str] | None = None) -> int:
    if sys.stdout is None or sys.stderr is None:
        devnull = open(os.devnull, "w", encoding="utf-8")
        sys.stdout = sys.stdout or devnull
        sys.stderr = sys.stderr or devnull

    parser = argparse.ArgumentParser(prog="dionix-gui", description="Launch the dionix graphical interface.")
    parser.add_argument("--host", default="127.0.0.1", help="Bind address (default: 127.0.0.1).")
    parser.add_argument("--port", type=int, default=8765, help="Preferred port (default: 8765).")
    parser.add_argument("-o", "--output", type=Path, default=default_download_dir(), help="Output directory.")
    parser.add_argument("--no-open", action="store_true", help="Do not auto-open the browser.")
    parser.add_argument("--token", default=None, help="Optional access token (recommended with --host 0.0.0.0).")
    args = parser.parse_args(argv)

    run_web_server(
        host=args.host,
        port=args.port,
        output_dir=args.output.expanduser().resolve(),
        open_browser=not args.no_open,
        access_token=args.token,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
