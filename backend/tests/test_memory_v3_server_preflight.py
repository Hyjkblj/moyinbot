import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path


BACKEND = Path(__file__).resolve().parents[1]
SCRIPT = BACKEND.parent / "deploy" / "memory_v3_preflight.py"


def prepare_database(path):
    with sqlite3.connect(path) as connection:
        connection.executescript("""
            CREATE TABLE schema_migrations(id TEXT PRIMARY KEY, applied_at TEXT NOT NULL);
            CREATE TABLE memory_consistency_confirmations(id TEXT PRIMARY KEY, request_hash TEXT);
            CREATE TABLE audit_jobs(id TEXT PRIMARY KEY, status TEXT, snapshot_json TEXT);
            CREATE TABLE node_submissions(id TEXT PRIMARY KEY, status TEXT);
            CREATE TABLE node_instances(id TEXT PRIMARY KEY, status TEXT);
            INSERT INTO schema_migrations VALUES ('20261211_memory_consistency_v3', '2026-12-11');
        """)


def test_preflight_is_read_only_and_never_displays_credentials(tmp_path):
    database = tmp_path / "server.sqlite"
    prepare_database(database)
    env_file = tmp_path / ".env"
    secret = "never-print-this-preflight-secret"
    env_file.write_text(
        "MEMORY_CONSISTENCY_V3_ENABLED=true\n"
        "MEMORY_HISTORY_BACKFILL_ENABLED=false\n"
        "ASSISTANT_CHAT_ENABLED=true\n"
        "ASSISTANT_CHAT_BASE_URL=https://api.example.invalid\n"
        f"ASSISTANT_CHAT_API_KEY={secret}\n"
        "ASSISTANT_CHAT_MODEL=synthetic-model\n", encoding="utf-8")
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    (runtime / "audit-job-runner.mts").write_text("// synthetic", encoding="utf-8")
    (runtime / "consistency-protocol.mts").write_text("// synthetic", encoding="utf-8")
    (runtime / "core").mkdir()
    (runtime / "core" / "index.js").write_text("// synthetic", encoding="utf-8")
    before = database.read_bytes()

    result = subprocess.run([sys.executable, str(SCRIPT), "--database", str(database),
                             "--runtime-root", str(runtime), "--env-file", str(env_file),
                             "--json"], capture_output=True, text=True, check=False)

    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["database"]["mode"] == "read-only"
    assert report["database"]["migrationPresent"] is True
    assert report["configuration"]["v3Enabled"] is True
    assert report["configuration"]["historyBackfillEnabled"] is False
    assert report["configuration"]["modelCredentialsConfigured"] is True
    assert report["runtime"]["ready"] is True
    assert report["overall"] == "ready_for_operator_review"
    assert secret not in result.stdout and "synthetic-model" not in result.stdout
    assert database.read_bytes() == before


def test_preflight_reports_missing_schema_and_closed_gate_without_mutation(tmp_path):
    database = tmp_path / "empty.sqlite"
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE unrelated(id INTEGER)")
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    before = database.read_bytes()

    result = subprocess.run([sys.executable, str(SCRIPT), "--database", str(database),
                             "--runtime-root", str(runtime), "--json"],
                            capture_output=True, text=True, check=False)

    assert result.returncode == 2
    report = json.loads(result.stdout)
    assert report["overall"] == "blocked"
    assert report["database"]["migrationPresent"] is False
    assert report["configuration"]["v3Enabled"] is False
    assert report["runtime"]["ready"] is False
    assert database.read_bytes() == before

def test_preflight_without_env_does_not_inherit_host_credentials(tmp_path):
    database = tmp_path / "server.sqlite"
    prepare_database(database)
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    result = subprocess.run([sys.executable, str(SCRIPT), "--database", str(database),
                             "--runtime-root", str(runtime), "--json"],
                            capture_output=True, text=True, check=False,
                            env={"PATH": os.environ.get("PATH", ""), "SYSTEMROOT": os.environ.get("SYSTEMROOT", "")})
    assert result.returncode == 2
    report = json.loads(result.stdout)
    assert report["configuration"]["modelCredentialsConfigured"] is False
    assert report["configuration"]["v3Enabled"] is False
