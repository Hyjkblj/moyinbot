"""JSON-owned dynamic content catalog, queue, input pins and safe result reads."""
import hashlib
import json
import uuid
from contextlib import closing
from datetime import UTC, datetime, timedelta

from app.repositories.flow_roster import student_roster_match_sql
from app.core.database import get_connection
from app.core.extension_state import command, current_state
from app.domain.content_templates import template_sources
from app.repositories import content_template_sources as sources, memory_agent_queries as q


def _now():
    return datetime.now(UTC).isoformat()


def _key(subject, version, target, instance_id=None):
    parts = [version, target] if instance_id is None else [version, target, instance_id]
    return f"subjects/{subject}/contentRendering/jobs/" + q.digest(parts)


def _catalog_key(version, target):
    return "contentRendering/catalog/" + q.digest([version, target])


def _epoch(subject):
    return current_state().get(f"subjects/{subject}/contentRendering/memoryRevision", 0)


def _ensure(identity, compiled, fallback):
    key = _key(identity["subject"], identity["version"]["id"], identity["target"],
               identity.get("instanceId"))
    tx = current_state()
    old = tx.get(key)
    if (old and old.get("status") != "cancelled" and old["sourceHash"] == identity["sourceHash"]
            and old["memoryRevision"] == _epoch(identity["subject"])):
        return old
    now = _now()
    job = {"key": key, "subjectKey": identity["subject"], "accountId": identity["account"]["id"],
           "userId": identity["account"].get("user_id"),
           "userGeneration": identity["account"].get("user_generation"),
           "instanceId": identity.get("instanceId"),
           "versionId": identity["version"]["id"], "target": identity["target"], "sourceHash": identity["sourceHash"],
           "memoryRevision": _epoch(identity["subject"]), "status": "queued", "attempts": 0,
           "createdAt": now, "updatedAt": now, "nextAttemptAt": now, "fallback": fallback,
           "variables": compiled["variables"], "renderRevision": (old or {}).get("renderRevision", 0)}
    tx.put(key, job)
    return job


def _job_identity(connection, job):
    if (isinstance(job.get("instanceId"), str) and isinstance(job.get("userId"), str)
            and isinstance(job.get("userGeneration"), str)):
        return sources.access_user(connection, job["instanceId"], job["userId"],
                                   job["userGeneration"], job["target"], visible=True)
    return sources.access(connection, job["accountId"], job["versionId"], job["target"])


def discover_catalogs(limit=20):
    """Only inspect flow configuration. Does not enter flows or create instances."""
    with closing(get_connection()) as connection:
        rows = connection.execute(
            """SELECT DISTINCT v.id,f.description FROM flow_versions v JOIN flows f ON f.id=v.flow_id
               WHERE v.status IN ('published','disabled') AND f.status='published' AND f.kind='normal'
               AND (v.version_no=(SELECT MAX(vv.version_no) FROM flow_versions vv WHERE vv.flow_id=f.id AND vv.status='published')
                    OR EXISTS (SELECT 1 FROM flow_instances i WHERE i.flow_version_id=v.id))
               AND v.config_snapshot LIKE '%memory-markdown-v1%' ORDER BY v.id""").fetchall()
        result = []
        for row in rows:
            from app.repositories.flow_runtime_state import version_config
            for target, value in template_sources(version_config(connection, row["id"]), row["description"]).items():
                result.append({"versionId": row["id"], "target": target, **value})
        return result


@command
def register_catalog(version_id, target, compiled, fallback):
    with closing(get_connection()) as connection:
        row = connection.execute("SELECT v.flow_id,f.description FROM flow_versions v JOIN flows f ON f.id=v.flow_id WHERE v.id=? AND v.status IN ('published','disabled') AND f.status='published'", (version_id,)).fetchone()
        if row is None:
            return False
        from app.repositories.flow_runtime_state import version_config
        value = template_sources(version_config(connection, version_id), row["description"]).get(target)
        if not value or value["sourceHash"] != compiled["sourceHash"]:
            return False
        key = _catalog_key(version_id, target)
        old = current_state().get(key)
        if not old or old["sourceHash"] != value["sourceHash"]:
            current_state().put(key, {**value, "versionId": version_id, "target": target,
                                     "variables": compiled["variables"], "fallback": fallback, "engineVersion": "1"})
        return True


@command
def discover_jobs(limit=50):
    tx = current_state()
    cursor = tx.get("control/contentRenderDiscoveryCursor", "")
    with closing(get_connection()) as connection:
        # Stable SQL keyset covers large rosters over multiple worker passes.
        rows = connection.execute(
            f"""SELECT DISTINCT a.id AS account_id,v.id AS version_id,
                      printf('%020d',a.id)||':'||v.id AS cursor_key
               FROM student_accounts a JOIN flow_roster_entries r ON {student_roster_match_sql()} AND r.status='active'
               JOIN flows f ON f.id=r.flow_id AND f.status='published' AND f.kind='normal'
               JOIN flow_versions v ON v.flow_id=f.id AND v.status IN ('published','disabled')
               LEFT JOIN flow_instances i ON i.flow_version_id=v.id AND i.student_account_id=a.id
               WHERE a.status='active' AND a.account_kind='normal' AND v.config_snapshot LIKE '%memory-markdown-v1%'
                 AND (v.version_no=(SELECT MAX(vv.version_no) FROM flow_versions vv WHERE vv.flow_id=f.id AND vv.status='published')
                      OR i.id IS NOT NULL)
                 AND printf('%020d',a.id)||':'||v.id>?
               ORDER BY cursor_key LIMIT ?""", (cursor, limit)).fetchall()
        queued = 0
        for row in rows:
            for _, catalog in tx.scan("contentRendering/catalog/"):
                if catalog["versionId"] != row["version_id"]:
                    continue
                try:
                    identity = sources.access(connection, row["account_id"], row["version_id"], catalog["target"])
                    if identity["sourceHash"] != catalog["sourceHash"]:
                        continue
                    _ensure(identity, catalog, catalog["fallback"])
                    queued += 1
                except (PermissionError, KeyError, ValueError):
                    continue
        tx.put("control/contentRenderDiscoveryCursor", rows[-1]["cursor_key"] if len(rows) == limit else "")
    return queued


@command
def claim_job():
    tx = current_state()
    now = _now()
    candidates = []
    for key, job in tx.scan("subjects/"):
        if "/contentRendering/jobs/" not in key:
            continue
        if (job["status"] == "queued" and job.get("nextAttemptAt", "") <= now) or (job["status"] == "running" and job.get("leaseUntil", "") <= now):
            candidates.append((job.get("createdAt", ""), key, job))
    for _, key, job in sorted(candidates):
        if job.get("attempts", 0) >= 3:
            failed = {**job, "status": "failed", "lastError": "attempt_limit"}
            failed.pop("capture", None)
            failed.pop("inputFingerprint", None)
            tx.put(key, failed)
            continue
        with closing(get_connection()) as connection:
            try:
                identity = _job_identity(connection, job)
            except (PermissionError, KeyError, ValueError):
                tx.put(key, {**job, "status": "cancelled"})
                continue
            if identity["sourceHash"] != job["sourceHash"]:
                tx.put(key, {**job, "status": "cancelled"})
                continue
            candidates_value, complete = sources.read_candidates(connection, identity)
            identity_value = sources.identity_values(identity, job["variables"])
            token = uuid.uuid4().hex
            capture = {"sourceHash": job["sourceHash"], "memoryRevision": _epoch(job["subjectKey"]),
                       "identityValues": identity_value,
                       "identityFingerprint": q.digest(identity_value),
                       "candidates": candidates_value, "complete": complete}
            fingerprint = q.digest(capture)
            job = {**job, "status": "running", "leaseToken": token, "leaseUntil": (datetime.now(UTC) + timedelta(seconds=90)).isoformat(),
                   "attempts": job.get("attempts", 0) + 1, "capture": capture, "inputFingerprint": fingerprint,
                   "memoryRevision": capture["memoryRevision"], "updatedAt": now}
            tx.put(key, job)
            return {**job, "source": identity["source"], "allowed": {
                definition["name"]: sources.allowed_candidates(definition, candidates_value) for definition in job["variables"]}}
    return None


def _valid_capture(connection, identity, job):
    capture = job.get("capture", {})
    if identity["sourceHash"] != job["sourceHash"] or _epoch(identity["subject"]) != capture.get("memoryRevision"):
        return False
    if q.digest(sources.identity_values(identity, job["variables"])) != capture.get(
            "identityFingerprint", q.digest(capture.get("identityValues", {}))):
        return False
    candidates, complete = sources.read_candidates(connection, identity)
    if complete != capture.get("complete", complete):
        return False
    expected = {item["ref"]: item["fingerprint"] for item in capture.get("candidates", [])}
    if expected != {item["ref"]: item["fingerprint"] for item in candidates}:
        return False
    return True


@command
def finish_job(key, token, rendered, values, dependencies):
    tx = current_state()
    job = tx.get(key)
    if not job or job["status"] != "running" or job.get("leaseToken") != token or job["leaseUntil"] <= _now():
        return False
    with closing(get_connection()) as connection:
        try:
            identity = _job_identity(connection, job)
        except (PermissionError, KeyError, ValueError):
            tx.put(key, {**job, "status": "cancelled", "lastError": "authorization_changed"})
            return False
        if not _valid_capture(connection, identity, job):
            queued = {**job, "status": "queued", "attempts": 0, "nextAttemptAt": _now(), "updatedAt": _now()}
            queued.pop("capture", None)
            queued.pop("inputFingerprint", None)
            tx.put(key, queued)
            return False
    visible_names = set(rendered.get("usedVariables", []))
    by_ref = {item["ref"]: item for item in job["capture"]["candidates"]}
    descriptions = []
    for name in sorted(visible_names):
        if name in job["capture"]["identityValues"]:
            descriptions.append({"variable": name, "description": "当前用户账号"})
        else:
            for ref in dependencies.get(name, []):
                if ref in by_ref:
                    descriptions.append({"variable": name, "description": by_ref[ref]["sourceDescription"]})
    # No resolved raw values are returned to students; only selected output nodes.
    public = {"format": rendered["format"], "nodes": rendered["nodes"], "sources": descriptions}
    status = "partial" if rendered["status"] == "partial" or not job["capture"]["complete"] else "ready"
    updated = {**job, "status": status, "result": public, "renderRevision": job.get("renderRevision", 0) + 1,
               "updatedAt": _now(), "expiresAt": (datetime.now(UTC) + timedelta(minutes=10)).isoformat()}
    updated["capture"] = {
        "memoryRevision": job["capture"]["memoryRevision"],
        "complete": job["capture"]["complete"],
        "identityFingerprint": job["capture"]["identityFingerprint"],
        "candidates": [{"ref": item["ref"], "fingerprint": item["fingerprint"]}
                       for item in job["capture"]["candidates"]],
    }
    updated.pop("leaseToken", None)
    updated.pop("leaseUntil", None)
    tx.put(key, updated)
    return True


@command
def fail_job(key, token):
    job = current_state().get(key)
    if not job or job.get("leaseToken") != token:
        return
    failed = {**job, "status": "queued" if job["attempts"] < 3 else "failed",
              "nextAttemptAt": (datetime.now(UTC) + timedelta(seconds=30 * job["attempts"])).isoformat(),
              "lastError": "template_runtime_unavailable", "updatedAt": _now()}
    failed.pop("capture", None)
    failed.pop("inputFingerprint", None)
    current_state().put(key, failed)


@command
def read_content(instance_id, account_id, target, retry=False):
    with closing(get_connection()) as connection:
        instance = connection.execute(
            """SELECT i.flow_version_id,v.flow_id FROM flow_instances i
               JOIN flow_versions v ON v.id=i.flow_version_id
               WHERE i.id=? AND i.student_account_id=?""", (instance_id, account_id)).fetchone()
        if instance is None:
            raise PermissionError("流程内容不存在或无权访问")
        version_id = instance["flow_version_id"]
        identity = sources.access(connection, account_id, version_id, target, visible=True, instance_id=instance_id)
        catalog = current_state().get(_catalog_key(version_id, target))
        if not catalog or catalog["sourceHash"] != identity["sourceHash"]:
            return {"status": "queued", "renderRevision": 0, "content": {"format": "memory-markdown-result-v1", "nodes": [], "sources": []}}
        job = _ensure(identity, catalog, catalog["fallback"])
        valid = (job["status"] in {"ready", "partial"} and job.get("expiresAt", "") > _now()
                 and _valid_capture(connection, identity, job))
        if valid:
            return {"status": job["status"], "renderRevision": job["renderRevision"], "content": job["result"]}
        if job["status"] in {"ready", "partial"} or (retry and job["status"] == "failed"):
            job = {**job, "status": "queued", "attempts": 0, "nextAttemptAt": _now(), "updatedAt": _now()}
            job.pop("capture", None)
            job.pop("inputFingerprint", None)
            current_state().put(job["key"], job)
        fallback = {"format": catalog["fallback"]["format"], "nodes": catalog["fallback"]["nodes"], "sources": []}
        return {"status": job["status"], "renderRevision": job["renderRevision"], "content": fallback}


@command(read_only=True)
def read_catalog(version_id, target):
    return current_state().get(_catalog_key(version_id, target))


def read_receiver_content(instance_id, user_id, user_generation, target, retry=False):
    """Read private dynamic content for the authorized canonical user generation."""
    with closing(get_connection()) as connection:
        instance = connection.execute(
            """SELECT i.flow_version_id, i.student_account_id, v.flow_id, f.description
               FROM flow_instances i
               JOIN flow_versions v ON v.id=i.flow_version_id
               JOIN flows f ON f.id=v.flow_id
               JOIN flow_roster_entries r ON r.id=i.assignment_id
               WHERE i.id=? AND i.receiver_user_id=? AND i.receiver_user_generation=?
                 AND r.status='active' AND r.binding_state='bound'
                 AND r.receiver_user_id=? AND r.receiver_user_generation=?
                 AND r.flow_id=v.flow_id
                 AND v.status IN ('published','disabled')
                 AND f.status='published' AND f.kind='normal'
                 AND (
                   EXISTS (SELECT 1 FROM teacher_accounts t
                           WHERE t.user_id=i.receiver_user_id
                             AND t.user_generation=i.receiver_user_generation AND t.status='active')
                   OR EXISTS (SELECT 1 FROM student_accounts a
                              WHERE a.id=i.student_account_id
                                AND a.user_id=i.receiver_user_id
                                AND a.user_generation=i.receiver_user_generation
                                AND a.status='active' AND a.account_kind='normal')
                 )""",
            (instance_id, user_id, user_generation, user_id, user_generation),
        ).fetchone()
        if instance is None:
            raise PermissionError("流程内容不存在或无权访问")
        if instance["student_account_id"] is not None:
            student = connection.execute(
                "SELECT user_id,user_generation FROM student_accounts WHERE id=?",
                (instance["student_account_id"],),
            ).fetchone()
            if (student is not None and student["user_id"] == user_id
                    and student["user_generation"] == user_generation):
                return read_content(instance_id, int(instance["student_account_id"]), target, retry=retry)
        identity = sources.access_user(connection, instance_id, user_id, user_generation,
                                       target, visible=True)
        catalog = read_catalog(str(instance["flow_version_id"]), target)
        if not catalog or catalog["sourceHash"] != identity["sourceHash"]:
            from app.services.content_template_engine import compile_source

            compiled = compile_source(identity["source"])
            catalog = {"sourceHash": identity["sourceHash"], "fallback": compiled["fallback"],
                       "variables": compiled["template"]["variables"]}
        job = _ensure(identity, catalog, catalog["fallback"])
        valid = (job["status"] in {"ready", "partial"} and job.get("expiresAt", "") > _now()
                 and _valid_capture(connection, identity, job))
        if valid:
            return {"status": job["status"], "renderRevision": job["renderRevision"],
                    "content": job["result"]}
        if job["status"] in {"ready", "partial"} or (retry and job["status"] == "failed"):
            job = {**job, "status": "queued", "attempts": 0, "nextAttemptAt": _now(),
                   "updatedAt": _now()}
            job.pop("capture", None)
            job.pop("inputFingerprint", None)
            current_state().put(job["key"], job)
        fallback = catalog["fallback"]
        return {"status": job["status"], "renderRevision": job["renderRevision"],
                "content": {"format": fallback["format"], "nodes": fallback["nodes"], "sources": []}}
