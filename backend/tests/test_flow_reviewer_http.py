"""Real HTTP checks with unrelated users whose legacy numeric IDs overlap."""

from test_unified_review_steps import (
    enter,
    manual_review_flow_config,
    publish_flow,
    submit,
    unified_student_client,
    upload_file,
)
from test_unified_review_steps import env as env  # noqa: PLC0414 -- register the shared pytest fixture

from app.core.config import settings
from app.core.database import get_connection
from app.services.export_job_worker import package_next_export
from app.services.security import utc_now_iso


def test_http_review_and_export_reject_cross_namespace_id_collision(env, monkeypatch, tmp_path):
    owner, receiver, _ = env
    monkeypatch.setattr(settings, "storage_root", str(tmp_path / "exports"))
    owner_me = owner.get("/api/me").json()
    number = owner_me["accountId"]
    with get_connection() as db:
        existing = db.execute("SELECT id FROM student_accounts WHERE id=?", (number,)).fetchone()
        if existing is None:
            now = utc_now_iso()
            db.execute("""INSERT INTO student_accounts
                (id,student_no,name,password_hash,phone,status,account_kind,created_at,updated_at)
                VALUES (?, 'collision-fixture','验收用户B','fixture',?,'active','normal',?,?)""",
                (number, f"189{number:08d}", now, now))
    other = unified_student_client(number)
    try:
        other_me = other.get("/api/me").json()
        assert owner_me["accountId"] == other_me["accountId"]
        assert owner_me["userId"] != other_me["userId"]
        config = manual_review_flow_config()
        config["nodes"].append({
            "id": "visible-node", "kind": "confirmation", "title": "公开确认", "requirement": "确认",
            "infoFields": [], "autoApprove": True,
        })
        published = publish_flow(owner, config, name="私有资源权限验收")
        flow_id = published["flowId"]
        with get_connection() as db:
            version_id = db.execute(
                "SELECT id FROM flow_versions WHERE flow_id=? AND status='published'", (flow_id,),
            ).fetchone()["id"]
        _, node_id = enter(receiver, flow_id)
        uploaded = upload_file(receiver, node_id)
        submit(receiver, node_id, {"file": {"fileId": uploaded["fileId"]}}, "collision-check-submit")
        detail = f"/api/workflow-admin/node-instances/{node_id}/manual-review"
        assert other.get(detail).status_code == 404
        allowed_detail = owner.get(detail)
        assert allowed_detail.status_code == 200, allowed_detail.text
        original = f"{detail}/files/{uploaded['fileId']}/download"
        assert other.get(original).status_code == 404
        base = f"/api/workflow-admin/versions/{version_id}/nodes"
        for suffix in ("file-node/manual-reviews", "visible-node/package/options", "visible-node/submissions/export"):
            denied = other.get(f"{base}/{suffix}")
            assert denied.status_code == 404, denied.text
            allowed = owner.get(f"{base}/{suffix}")
            assert allowed.status_code == 200, f"{suffix}: {allowed.text}"
        # Review authorization does not remove the protected-node export policy.
        assert owner.get(f"{base}/file-node/package/options").status_code == 404
        denied = other.post(f"/api/workflow-admin/versions/{version_id}/export-jobs")
        assert denied.status_code == 404, denied.text
        allowed = owner.post(f"/api/workflow-admin/versions/{version_id}/export-jobs")
        assert allowed.status_code == 200, allowed.text
        job_id = allowed.json()["id"]
        assert other.post(f"/api/workflow-admin/export-jobs/{job_id}/seen").status_code == 404
        assert other.get(f"/api/workflow-admin/export-jobs/{job_id}/download").status_code == 404
        package_next_export()
        download = owner.get(f"/api/workflow-admin/export-jobs/{job_id}/download")
        assert download.status_code == 200, download.text
        assert download.content.startswith(b"PK")
        with get_connection() as db:
            job = db.execute("SELECT * FROM material_export_jobs WHERE id=?", (job_id,)).fetchone()
            assert (job["owner_user_id"], job["owner_user_generation"]) == (
                owner_me["userId"], owner_me["userGeneration"],
            )
    finally:
        other.close()


def test_legacy_cookie_enters_the_same_canonical_review_authorization(env):
    owner, _, _ = env
    published = publish_flow(owner, manual_review_flow_config(), name="兼容会话权限验收")
    legacy_token = owner.cookies.get("teacher_session")
    assert legacy_token
    owner.cookies.clear()
    owner.cookies.set("teacher_session", legacy_token)
    with get_connection() as db:
        version_id = db.execute(
            "SELECT id FROM flow_versions WHERE flow_id=? AND status='published'", (published["flowId"],),
        ).fetchone()["id"]
    response = owner.get(f"/api/workflow-admin/versions/{version_id}/nodes/file-node/manual-reviews")
    assert response.status_code == 200, response.text
    response = owner.post(f"/api/workflow-admin/versions/{version_id}/export-jobs")
    assert response.status_code == 200, response.text
