"""Local first-run playground launched by Demo-Onboarding.bat."""

import subprocess
import sys
import tempfile
import threading
import webbrowser
from pathlib import Path

from flask import jsonify, request
from werkzeug.serving import make_server

from .webui import create_app


def serve_demo(directory: str) -> None:
    app = create_app(str(Path(directory) / "seekarr.db"))

    @app.get("/demo/api/v3/<path:resource>")
    def demo_arr(resource: str):
        if request.headers.get("X-Api-Key") != "demo":
            return jsonify({"error": "Use the demo API key printed in the console."}), 401
        if resource == "system/status":
            return jsonify({"instanceName": "Onboarding demo"})
        if resource.startswith("wanted/") or resource == "queue":
            return jsonify({"records": [], "totalRecords": 0})
        return jsonify([])

    with make_server("127.0.0.1", 0, app, threaded=True) as server:
        url = f"http://127.0.0.1:{server.server_port}"
        print(
            f"Open Seekarr: {url}\n\nChoose Radarr or Sonarr, then enter:\n"
            f"  Server URL: {url}/demo\n  API key:    demo\n\n"
            "Press Ctrl+C to stop. Each launch starts fresh.",
            flush=True,
        )
        threading.Thread(target=webbrowser.open, args=(url,), daemon=True).start()
        server.serve_forever()


if __name__ == "__main__":
    try:
        if len(sys.argv) == 2:
            serve_demo(sys.argv[1])
        else:
            # Close the server process (including its scheduler threads) before
            # removing SQLite files on Windows.
            with tempfile.TemporaryDirectory(prefix="seekarr-onboarding-") as directory:
                subprocess.run([sys.executable, "-u", "-m", __spec__.name, directory], check=True)
    except KeyboardInterrupt:
        pass
