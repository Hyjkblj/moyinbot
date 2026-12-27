"""User/generation authorization independent of legacy credential numbering."""

import json
from types import SimpleNamespace

import pytest

from app.core.config import settings
from app.core.database import get_connection
from app.repositories import export_jobs, manual_reviews, teacher_node_exports
from app.services import export_job_worker

OWNER = {"userId": "u_owner", "userGeneration": "g_owner", "accountType": "teacher", "accountId": 27}
OTHER = {"userId": "u_other", "userGeneration": "g_other", "accountType": "student", "accountId": 27}
FLOW = {
    "id": "task", "owner_id": "27", "publisher_user_id": "u_owner",
    "publisher_user_generation": "g_owner", "visibility": "private",
    "visibility_org_ids_json": "[]", "include_descendants": 0,
}


@pytest.fixture
def database(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "authorization.db"))
    monkeypatch.setattr(settings, "storage_root", str(tmp_path / "storage"))
    with get_connection() as db:
        db.executescript("""
            CREATE TABLE teacher_accounts (
                id INTEGER PRIMARY KEY, user_id TEXT, user_generation TEXT,
                status TEXT, created_at TEXT);
            CREATE TABLE student_accounts (
                id INTEGER PRIMARY KEY, user_id TEXT, user_generation TEXT,
                status TEXT, account_kind TEXT, created_at TEXT);
            INSERT INTO teacher_accounts VALUES (27,'u_owner','g_owner','active','2026-01-01');
            INSERT INTO student_accounts VALUES (27,'u_other','g_other','active','normal','2026-01-01');
            CREATE TABLE flows (
                id TEXT PRIMARY KEY, owner_id TEXT, publisher_user_id TEXT,
                publisher_user_generation TEXT, visibility TEXT, visibility_org_ids_json TEXT,
                include_descendants INTEGER, name TEXT, kind TEXT, status TEXT, created_at TEXT);
            INSERT INTO flows VALUES (
                'task','27','u_owner','g_owner','private','[]',0,'Synthetic task','normal','published','2026-02-01');
            CREATE TABLE flow_versions (
                id TEXT PRIMARY KEY, flow_id TEXT, status TEXT, config_snapshot TEXT,
                published_by TEXT, version_no INTEGER);
            INSERT INTO flow_versions VALUES ('version','task','published','{"nodes":[],"edges":[]}','27',1);
            CREATE TABLE flow_preview_sessions (
                flow_version_id TEXT, teacher_account_id INTEGER, status TEXT, expires_at TEXT);
            CREATE TABLE material_export_jobs (
                id TEXT PRIMARY KEY, teacher_id INTEGER, owner_user_id TEXT, owner_user_generation TEXT,
                version_id TEXT, flow_name TEXT, status TEXT, created_at TEXT, finished_at TEXT,
                expires_at TEXT, seen_at TEXT, error TEXT, filename TEXT);
            CREATE UNIQUE INDEX active_unified_material_export_job
                ON material_export_jobs(owner_user_id,version_id)
                WHERE owner_user_id IS NOT NULL AND status IN ('pending','running');
        """)
    monkeypatch.setattr(manual_reviews, "version_config", lambda *_: {
        "nodes": [{"id": "review", "kind": "file", "fileReviewSteps": [{"kind": "manual"}]}],
        "edges": [],
    })
    monkeypatch.setattr(teacher_node_exports, "version_config", lambda *_: {"nodes": [], "edges": []})
    yield


@pytest.mark.parametrize("actor", [OTHER, {"accountId": 27}, {"id": 27}])
def test_numeric_credential_collision_never_grants_flow_ownership(actor):
    assert not manual_reviews.reviewer_authorized_for_flow(FLOW, actor)


@pytest.mark.parametrize("generation", [None, "", "g_previous"])
def test_owner_user_id_alone_does_not_grant_another_generation_access(generation):
    actor = {**OWNER, "userGeneration": generation}
    flow = {**FLOW, "owner_id": OWNER["userId"]}
    assert not manual_reviews.reviewer_authorized_for_flow(flow, actor)


@pytest.mark.parametrize("kind,account_id", [("student", 27), ("teacher", 98)])
def test_owner_policy_uses_the_user_pair_instead_of_credential_origin(kind, account_id):
    assert manual_reviews.reviewer_authorized_for_flow(
        FLOW, {**OWNER, "accountType": kind, "accountId": account_id},
    )


def test_unanchored_flow_cannot_be_claimed_by_an_unqualified_numeric_id():
    assert not manual_reviews.reviewer_authorized_for_flow(
        {"owner_id": "27", "visibility": "private"}, OWNER,
    )


def test_organization_ancestor_requires_the_flow_descendant_setting():
    scope = {"directIds": ["child"], "ancestorIds": ["parent"]}
    flow = {**FLOW, "visibility": "organization", "visibility_org_ids_json": '["parent"]'}
    assert not manual_reviews.reviewer_authorized_for_flow(flow, OTHER, organization_scope=scope)
    assert manual_reviews.reviewer_authorized_for_flow(
        {**flow, "include_descendants": 1}, OTHER, organization_scope=scope,
    )


@pytest.mark.parametrize("owner_key", [27, "27", "u_other"])
def test_export_does_not_bypass_the_actor_using_its_owner_key(database, owner_key):
    with get_connection() as db, pytest.raises(KeyError):
        export_jobs._authorized_version(db, "version", owner_key, OTHER)


def test_manual_review_and_export_recheck_current_user_generation(database):
    with get_connection() as db:
        assert export_jobs._authorized_version(db, "version", 27, OWNER)["id"] == "task"
        assert manual_reviews._version(db, "version", "review", 27, OWNER)[0]["flow_id"] == "task"
        db.execute("UPDATE teacher_accounts SET user_generation='g_recreated' WHERE id=27")
        with pytest.raises(KeyError):
            export_jobs._authorized_version(db, "version", 27, OWNER)
        with pytest.raises(KeyError):
            manual_reviews._version(db, "version", "review", 27, OWNER)


def test_unified_owner_can_export_without_a_numeric_owner_alias(database):
    with get_connection() as db:
        db.execute("UPDATE flows SET owner_id='u_owner' WHERE id='task'")
    result = teacher_node_exports.get_version_submission_export("version", 27, reviewer=OWNER)
    assert result.flow_name == "Synthetic task"


def test_organization_review_is_rechecked_after_membership_revocation(database, monkeypatch):
    from app.repositories import organizations

    scope = {"directIds": ["org"], "ancestorIds": ["org"]}
    monkeypatch.setattr(organizations, "scope", lambda *_: scope)
    with get_connection() as db:
        db.execute("UPDATE flows SET visibility='organization',visibility_org_ids_json=?", (json.dumps(["org"]),))
        assert export_jobs._authorized_version(db, "version", 27, OTHER)["id"] == "task"
        scope["directIds"] = []
        scope["ancestorIds"] = []
        with pytest.raises(KeyError):
            export_jobs._authorized_version(db, "version", 27, OTHER)


@pytest.mark.parametrize("generation", [None, "g_previous"])
def test_export_worker_cannot_rehydrate_an_unbound_or_old_generation(database, generation):
    with pytest.raises(KeyError):
        export_jobs.reviewer_for_job({"id": "job", "owner_user_id": "u_owner", "owner_user_generation": generation})


def test_an_invalid_worker_identity_never_falls_back_to_legacy_export(database, monkeypatch):
    with get_connection() as db:
        db.execute("""INSERT INTO material_export_jobs
            (id,owner_user_id,owner_user_generation,version_id,status,created_at)
            VALUES ('stale','u_owner','g_previous','version','pending','2026-02-01')""")
    called = []
    monkeypatch.setattr(export_job_worker, "get_version_submission_export", lambda *a, **k: called.append((a, k)))
    export_job_worker.package_next_export()
    assert not called
    with get_connection() as db:
        assert db.execute("SELECT status FROM material_export_jobs WHERE id='stale'").fetchone()[0] == "failed"


def test_export_worker_rechecks_permission_before_completing_the_archive(database, monkeypatch):
    job = export_jobs.create_export_job("version", 27, reviewer=OWNER)

    def build_archive(selection, *, directory):
        directory.mkdir(parents=True)
        path = directory / "version-package.zip"
        path.write_bytes(b"synthetic archive")
        with get_connection() as db:
            db.execute("UPDATE teacher_accounts SET status='disabled' WHERE id=27")
        return SimpleNamespace(path=path, filename="synthetic.zip")

    monkeypatch.setattr(export_job_worker, "build_version_submission_archive", build_archive)
    export_job_worker.package_next_export()
    with get_connection() as db:
        assert db.execute("SELECT status FROM material_export_jobs WHERE id=?", (job["id"],)).fetchone()[0] == "failed"
    assert not export_job_worker.export_job_directory(job["id"]).exists()


def test_export_worker_completes_for_the_current_user_and_keeps_the_requester_fence(database, monkeypatch):
    job = export_jobs.create_export_job("version", 27, reviewer=OWNER)

    def build_archive(selection, *, directory):
        directory.mkdir(parents=True)
        path = directory / "version-package.zip"
        path.write_bytes(b"synthetic archive")
        return SimpleNamespace(path=path, filename="synthetic.zip")

    monkeypatch.setattr(export_job_worker, "build_version_submission_archive", build_archive)
    export_job_worker.package_next_export()
    assert export_jobs.owned_export_job(job["id"], 27, reviewer=OWNER)["status"] == "completed"
    with pytest.raises(KeyError):
        export_jobs.owned_export_job(job["id"], 27, reviewer=OTHER)


def test_new_generation_does_not_reuse_or_get_blocked_by_an_old_active_job(database):
    job = export_jobs.create_export_job("version", 27, reviewer=OWNER)
    with get_connection() as db:
        db.execute("UPDATE teacher_accounts SET user_generation='g_new' WHERE id=27")
        db.execute("UPDATE flows SET publisher_user_generation='g_new' WHERE id='task'")
    actor = {**OWNER, "userGeneration": "g_new"}
    replacement = export_jobs.create_export_job("version", 27, reviewer=actor)
    assert replacement["id"] != job["id"]
    with get_connection() as db:
        assert db.execute("SELECT status FROM material_export_jobs WHERE id=?", (job["id"],)).fetchone()[0] == "failed"
    with pytest.raises(KeyError):
        export_jobs.owned_export_job(job["id"], 27, reviewer=actor)


def test_private_submission_check_reads_the_authorized_version_snapshot(database):
    assert export_jobs.version_has_private_submissions("version", 27, reviewer=OWNER) is False
    with pytest.raises(KeyError):
        export_jobs.version_has_private_submissions("version", 27, reviewer=OTHER)
