"""Accidental-side-effect guard for migration rehearsal Python processes only.

Activate explicitly using PYTHONPATH and MOYIN_PREFLIGHT_ROOT. This supplements
isolated configuration; it is not an OS security boundary for hostile code.
"""

import os
import sys
from pathlib import Path
from urllib.parse import unquote, urlsplit

_root_value = os.environ.get("MOYIN_PREFLIGHT_ROOT")
if _root_value:
    _root = Path(_root_value).resolve(strict=True)

    def _inside(path, directory_fd=None):
        if isinstance(path, int):
            return True
        decoded = os.fsdecode(path)
        if decoded == os.devnull:
            return True
        if decoded.startswith("file:"):
            decoded = unquote(urlsplit(decoded).path)
        resolved = Path(decoded)
        if (
            not resolved.is_absolute()
            and directory_fd is not None
            and directory_fd >= 0
        ):
            resolved = Path(os.readlink(f"/proc/self/fd/{directory_fd}")) / resolved
        resolved = resolved.resolve()
        return resolved == _root or _root in resolved.parents

    def _write(path, directory_fd=None):
        if not _inside(path, directory_fd):
            raise PermissionError("Preflight write outside sandbox denied")

    def _audit(event, args):
        if event == "open":
            flags = args[2] or 0
            if flags & (
                os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
            ):
                _write(args[0])
        elif event == "sqlite3.connect" and args[0] != ":memory:":
            _write(args[0])
        elif event in {"os.remove", "os.rmdir"}:
            _write(args[0], args[1])
        elif event == "os.mkdir":
            _write(args[0], args[2])
        elif event in {"os.chmod", "os.chown", "os.utime", "os.truncate"}:
            _write(args[0])
        elif event in {"os.rename", "os.link", "os.symlink"}:
            _write(args[0], args[2] if len(args) > 3 else None)
            _write(args[1], args[3] if len(args) > 3 else None)
        elif event in {"socket.connect", "socket.bind"}:
            address = args[1]
            if not isinstance(address, (str, bytes)) or not _inside(address):
                raise PermissionError("Preflight network or foreign IPC denied")
        elif event == "subprocess.Popen":
            command = args[1]
            if (
                not isinstance(command, (list, tuple))
                or len(command) != 4
                or command[0] != sys.executable
                or list(command[1:3]) != ["-B", "-c"]
                or command[3] != "from app.core.extension_state import serve; serve()"
            ):
                raise PermissionError(
                    "Preflight permits only its isolated JSON owner subprocess"
                )
        elif event in {"os.system", "os.exec", "os.posix_spawn", "pty.spawn"}:
            raise PermissionError("Preflight external command denied")

    sys.addaudithook(_audit)
    os.environ["MOYIN_PREFLIGHT_GUARD_ACTIVE"] = "1"
