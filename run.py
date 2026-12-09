"""Start CompuCAD: python run.py [--port 8765] [--no-browser]

If a server is already listening on the port (e.g. the Windows-startup background server),
just open the browser on it instead of failing to bind.
"""
import argparse
import socket
import threading
import webbrowser

import uvicorn


def _port_in_use(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex((host, port)) == 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--no-browser", action="store_true")
    a = ap.parse_args()
    url = f"http://{a.host}:{a.port}"
    if _port_in_use(a.host, a.port):
        print(f"CompuCAD is already running at {url}")
        if not a.no_browser:
            webbrowser.open(url)
        raise SystemExit(0)
    if not a.no_browser:
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    uvicorn.run("cad.server:app", host=a.host, port=a.port, log_level="warning")
