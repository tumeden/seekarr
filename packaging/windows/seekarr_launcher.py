"""Entry point for the portable Windows build (seekarr.exe)."""

from __future__ import annotations

import argparse
import os
import socket
import sys
import threading
import time
import traceback
import webbrowser
from pathlib import Path

from seekarr.webui import main as webui_main


def default_db_path() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "Seekarr" / "seekarr.db"


def port_is_open(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            return True
    except OSError:
        return False


def open_browser_when_ready(port: int) -> None:
    for _ in range(60):
        if port_is_open(port):
            webbrowser.open(f"http://127.0.0.1:{port}")
            return
        time.sleep(0.5)


def main() -> int:
    parser = argparse.ArgumentParser(prog="seekarr", description="Seekarr Web UI")
    parser.add_argument("--db-path", type=Path, default=default_db_path(), help="Database file (default: %(default)s)")
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Bind host. Use 0.0.0.0 to allow other devices on your network (default: %(default)s)",
    )
    parser.add_argument("--port", type=int, default=8788, help="Bind port (default: %(default)s)")
    parser.add_argument("--no-browser", action="store_true", help="Do not open the Web UI in a browser")
    args = parser.parse_args()

    if port_is_open(args.port):
        raise RuntimeError(f"Port {args.port} is already in use. Seekarr may already be running, or try --port 8789.")

    db_path = args.db_path.resolve()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    print(f"Seekarr is starting at http://127.0.0.1:{args.port}")
    print(f"Data folder: {db_path.parent}")
    print("Keep this window open. Press Ctrl+C to stop.", flush=True)
    if not args.no_browser:
        threading.Thread(target=open_browser_when_ready, args=(args.port,), daemon=True).start()

    sys.argv = [sys.argv[0], "--db-path", str(db_path), "--host", args.host, "--port", str(args.port)]
    return webui_main()


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(0) from None
    except Exception:
        traceback.print_exc()
        # A double-clicked console closes at once, so leave the error readable.
        if sys.stdin is not None and sys.stdin.isatty():
            input("Press Enter to close...")
        raise SystemExit(1) from None
