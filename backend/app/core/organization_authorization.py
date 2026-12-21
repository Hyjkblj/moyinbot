"""Coordinate organization changes with writes that depend on memberships."""

import os
import time
from contextlib import contextmanager

from app.core.extension_state import state_root
from app.domain.task_access import TaskError

if os.name == "nt":
    import msvcrt
else:
    import fcntl


@contextmanager
def organization_authorization():
    # Callers acquire this lock before reading the owner or opening a SQL write
    # transaction. The owner can itself need the SQL writer during maintenance.
    root = state_root()
    root.mkdir(parents=True, exist_ok=True)
    with (root / "organization-authorization.lock").open("a+b") as lock:
        deadline = time.monotonic() + 5
        while True:
            try:
                if os.name == "nt":
                    lock.seek(0)
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if time.monotonic() >= deadline:
                    raise TaskError(503, "SOURCE_UNAVAILABLE", "组织权限正在更新，请稍后重试") from exc
                time.sleep(0.025)
        yield
