"""Windows desktop app: runs Seekarr in its own window with a tray icon."""

from __future__ import annotations

import argparse
import ctypes
import logging
import os
import socket
import sys
import threading
import webbrowser
import winreg
from ctypes import wintypes
from pathlib import Path

import pystray
import webview
from PIL import Image
from waitress import create_server

from seekarr.webui import create_app

APP_NAME = "Seekarr"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
MAX_LOG_BYTES = 5 * 1024 * 1024
ERROR_ALREADY_EXISTS = 183
SM_SHUTTINGDOWN = 0x2000

logger = logging.getLogger("seekarr.desktop")
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.CreateEventW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
kernel32.CreateEventW.restype = wintypes.HANDLE
kernel32.SetEvent.argtypes = [wintypes.HANDLE]
kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]


def default_db_path() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / APP_NAME / "seekarr.db"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="seekarr")
    parser.add_argument("--db-path", type=Path, default=default_db_path())
    parser.add_argument("--host", default="127.0.0.1", help="Use 0.0.0.0 to allow other devices on your network")
    parser.add_argument("--port", type=int, default=8788, help="First port to try")
    parser.add_argument("--minimized", action="store_true", help="Start in the system tray")
    return parser.parse_args()


def open_log(data_dir: Path) -> None:
    """A windowed app has no console, so send all output to a log file."""
    path = data_dir / "seekarr.log"
    if path.exists() and path.stat().st_size > MAX_LOG_BYTES:
        path.replace(data_dir / "seekarr.old.log")
    sys.stdout = sys.stderr = open(path, "a", encoding="utf-8", buffering=1)  # noqa: SIM115


def find_free_port(first: int) -> int:
    for port in range(first, first + 10):
        with socket.socket() as probe:
            probe.settimeout(0.5)
            if probe.connect_ex(("127.0.0.1", port)) != 0:
                return port
    raise RuntimeError(f"Ports {first} to {first + 9} are all in use.")


def startup_command() -> str:
    return f'"{sys.executable}" --minimized'


def starts_with_windows() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            return winreg.QueryValueEx(key, APP_NAME)[0] == startup_command()
    except OSError:
        return False


def toggle_start_with_windows() -> None:
    enabled = starts_with_windows()
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
        if enabled:
            winreg.DeleteValue(key, APP_NAME)
        else:
            winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, startup_command())


def has_webview2() -> bool:
    from webview.platforms import winforms

    return bool(winforms.is_chromium)


class DesktopApp:
    def __init__(self, url: str, data_dir: Path, minimized: bool) -> None:
        self.url = url
        self.data_dir = data_dir
        self.minimized = minimized
        self.window: webview.Window | None = None
        self.quitting = False
        self.explained_tray = False
        self.icon = pystray.Icon(
            APP_NAME,
            Image.open(Path(__file__).resolve().parent / "seekarr.ico"),
            APP_NAME,
            pystray.Menu(
                pystray.MenuItem("Open Seekarr", self.show, default=True),
                pystray.MenuItem("Open in browser", lambda: webbrowser.open(self.url)),
                pystray.MenuItem("Open data folder", lambda: os.startfile(self.data_dir)),
                pystray.MenuItem(
                    "Start with Windows",
                    toggle_start_with_windows,
                    checked=lambda _item: starts_with_windows(),
                ),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Quit", self.quit),
            ),
        )

    def show(self) -> None:
        if self.window is None:
            webbrowser.open(self.url)
            return
        self.window.show()
        if self.window_minimized:
            self.window.restore()

    def quit(self) -> None:
        self.quitting = True
        self.icon.stop()
        if self.window is not None:
            self.window.destroy()

    def on_closing(self) -> bool:
        # Scheduled searches need the app running, so closing the window only hides it.
        if self.quitting or ctypes.windll.user32.GetSystemMetrics(SM_SHUTTINGDOWN):
            return True
        self.window.hide()
        if not self.explained_tray:
            self.explained_tray = True
            self.icon.notify("Seekarr is still running here. Right-click the icon to quit.", APP_NAME)
        return False

    def set_minimized(self, value: bool) -> None:
        self.window_minimized = value

    def listen_for_second_launch(self, event: int) -> None:
        while kernel32.WaitForSingleObject(event, 0xFFFFFFFF) == 0:
            self.show()

    def run(self, event: int) -> None:
        self.window_minimized = False
        if not has_webview2():
            logger.warning("Microsoft Edge WebView2 is not installed; using the browser instead.")
            threading.Thread(target=self.listen_for_second_launch, args=(event,), daemon=True).start()
            if not self.minimized:
                webbrowser.open(self.url)
            self.icon.run()
            return

        self.window = webview.create_window(
            APP_NAME,
            self.url,
            width=1360,
            height=860,
            min_size=(480, 480),
            hidden=self.minimized,
            background_color="#0f1017",
            text_select=True,
            zoomable=True,
        )
        self.window.events.closing += self.on_closing
        self.window.events.minimized += lambda: self.set_minimized(True)
        self.window.events.restored += lambda: self.set_minimized(False)
        self.window.events.loaded += lambda: logger.info("Window loaded")
        self.icon.run_detached()
        webview.start(
            lambda: threading.Thread(target=self.listen_for_second_launch, args=(event,), daemon=True).start(),
            private_mode=False,
            storage_path=str(self.data_dir / "webview"),
        )
        self.icon.stop()


def main() -> int:
    args = parse_args()

    # A second launch asks the running app to show its window, then exits.
    event = kernel32.CreateEventW(None, False, False, "Local\\Seekarr.ShowWindow")
    if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
        kernel32.SetEvent(event)
        return 0

    db_path = args.db_path.resolve()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    open_log(db_path.parent)

    port = find_free_port(args.port)
    server = create_server(create_app(str(db_path)), host=args.host, port=port, threads=8)
    threading.Thread(target=server.run, name="seekarr-web", daemon=True).start()
    logger.info("Serving on http://%s:%s", args.host, port)

    DesktopApp(f"http://127.0.0.1:{port}", db_path.parent, args.minimized).run(event)
    return 0


if __name__ == "__main__":
    try:
        exit_code = main()
    except Exception as exc:
        logging.getLogger("seekarr.desktop").exception("Seekarr could not start")
        ctypes.windll.user32.MessageBoxW(None, f"Seekarr could not start.\n\n{exc}", APP_NAME, 0x10)
        exit_code = 1
    sys.exit(exit_code)
