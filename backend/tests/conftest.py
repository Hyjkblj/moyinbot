"""Shared pytest bootstrap.

Keep OpenBLAS single-threaded: it reserves a large buffer per CPU thread at import
time (~750 MB for numpy on this 24-thread host), and the suite's state server
processes inherit this environment.
"""

import os

import pytest

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")


@pytest.fixture(autouse=True)
def _isolate_object_storage(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the app lifespan from sweeping a real OSS bucket during tests."""
    from app.core.config import settings

    for name in (
        "oss_endpoint",
        "oss_bucket",
        "oss_access_key_id",
        "oss_access_key_secret",
    ):
        monkeypatch.setattr(settings, name, "")
