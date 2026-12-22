"""Start a built seekarr.exe and check that the server, window and tray behavior work."""

from __future__ import annotations

import ctypes
import subprocess
import sys
import tempfile
import time
import urllib.request
from collections.abc import Callable
from pathlib import Path

from PIL import ImageGrab

PORT = 8799
WM_CLOSE = 0x0010
user32 = ctypes.windll.user32


def wait_for(what: str, check: Callable[[], object], timeout: int = 40) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if check():
                print(f"ok: {what}", flush=True)
                return
        except OSError:
            pass
        time.sleep(0.5)
    raise SystemExit(f"FAILED: {what}")


def get(path: str) -> bytes:
    with urllib.request.urlopen(f"http://127.0.0.1:{PORT}{path}", timeout=5) as response:
        return response.read()


def main() -> None:
    exe, screenshot = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
    data_dir = Path(tempfile.mkdtemp())
    command = [str(exe), "--port", str(PORT), "--db-path", str(data_dir / "seekarr.db")]
    log = data_dir / "seekarr.log"

    def window() -> int:
        return user32.FindWindowW(None, "Seekarr")

    def visible() -> bool:
        return bool(window() and user32.IsWindowVisible(window()))

    app = subprocess.Popen(command)
    try:
        wait_for("server responds", lambda: b"<title>Seekarr" in get("/"))
        for path in ("/assets/logo.svg", "/assets/css/styles.css", "/assets/js/init.js", "/api/auth/status"):
            get(path)
        wait_for("page loads in the window", lambda: "Window loaded" in log.read_text(encoding="utf-8"))
        wait_for("window is visible", visible)
        time.sleep(4)
        ImageGrab.grab().save(screenshot)

        user32.PostMessageW(window(), WM_CLOSE, 0, 0)
        wait_for("closing hides the window", lambda: not visible())
        get("/")
        if app.poll() is not None:
            raise SystemExit("FAILED: the app stopped when its window was closed")

        subprocess.run(command, check=True, timeout=30)
        wait_for("second launch shows the window again", visible)
    finally:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(app.pid)], check=False, capture_output=True)
        if log.exists():
            print(log.read_text(encoding="utf-8"))


if __name__ == "__main__":
    main()
