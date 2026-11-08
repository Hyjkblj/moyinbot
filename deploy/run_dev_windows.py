"""Windows implementation of run_dev.sh, executed through run_isolated.ps1."""
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NODE = ROOT / ".local/node/bin/node.exe"
VITE = ROOT / "frontend/node_modules/vite/bin/vite.js"


def main():
    if not NODE.is_file() or not VITE.is_file():
        raise SystemExit("Install project Node.js 24.18.0 and frontend dependencies first.")
    for port in (9000, 6173):
        with socket.socket() as sock:
            try:
                sock.bind(("127.0.0.1", port))
            except OSError:
                raise SystemExit(f"Port {port} is already in use; no existing process was stopped.") from None
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "VITE_API_PROXY_TARGET": "http://127.0.0.1:9000"}
    env["PATH"] = str(NODE.parent) + os.pathsep + env.get("PATH", "")
    def stop_json_owner():
        subprocess.run([sys.executable, "-B", "-c",
                        "from app.core.extension_state import shutdown_existing; shutdown_existing()"],
                       cwd=ROOT / "backend", env=env, timeout=40, check=False,
                       creationflags=subprocess.CREATE_NO_WINDOW)

    stop_json_owner()
    children = []

    def stop(_signum, _frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    try:
        children.append(subprocess.Popen([sys.executable, "-B", "-m", "uvicorn", "app.main:app",
                                          "--host", "127.0.0.1", "--port", "9000"],
                                         cwd=ROOT / "backend", env=env))
        children.append(subprocess.Popen([str(NODE), str(VITE), "--host", "127.0.0.1", "--port", "6173", "--strictPort"],
                                         cwd=ROOT / "frontend", env=env))
        print("Moyin development: http://localhost:6173 (API 127.0.0.1:9000)", flush=True)
        while all(child.poll() is None for child in children):
            time.sleep(.5)
        return next((child.returncode for child in children if child.returncode is not None), 1)
    except KeyboardInterrupt:
        return 0
    finally:
        for child in children:
            if child.poll() is None:
                child.terminate()
        for child in children:
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
        stop_json_owner()


if __name__ == "__main__":
    raise SystemExit(main())
