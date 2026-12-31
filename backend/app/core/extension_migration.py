"""Backup, import and retire local-only SQL extension tables."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sqlite3
import uuid
from datetime import UTC, datetime, timedelta

from app.core.extension_state import command, current_state, subject_aliases, subject_key, subject_identity, state_root, validate_subject

LEGACY_TABLES = (
    "student_reflections", "student_companion_turns", "student_interaction_profiles",
    "student_memory", "student_affect_state", "personality_events", "notification_preferences",
    "bot_sso_tokens", "bot_bind_codes", "bot_outbox", "bot_request_nonces",
    "bot_action_idempotency", "wecom_identity_bindings",
)
MIGRATION_ID = "20261108_extensions_json_only"


def _tables(connection):
    return {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _fingerprint(connection):
    tables = _tables(connection)
    content = {table: [dict(row) for row in connection.execute(f'SELECT * FROM "{table}" ORDER BY rowid')]
        for table in LEGACY_TABLES if table in tables}
    raw = json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


@command
def import_legacy_extensions(fingerprint):
    from app.core.database import get_connection
    from app.repositories.student_companion import import_legacy_companion
    tx = current_state()
    marker = tx.get("control/sqlMigration")
    if marker:
        if marker["fingerprint"] != fingerprint:
            raise ValueError("旧扩展数据与已迁移快照不一致，禁止覆盖 JSON，请从配套备份恢复")
        return marker["counts"]
    with get_connection() as connection:
        connection.execute("BEGIN")
        if _fingerprint(connection) != fingerprint:
            raise ValueError("扩展数据在迁移期间发生变化，请停止写入后重试")
        tables = _tables(connection)
        counts = {table: connection.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
            for table in LEGACY_TABLES if table in tables}
        if "wecom_identity_bindings" in tables:
            identities = set()
            for row in connection.execute("SELECT * FROM wecom_identity_bindings"):
                subject = subject_key(row["account_role"], row["account_id"], connection, allow_inactive=True)
                identity = (row["corp_id"], row["platform"], row["wecom_user_id"])
                if identity in identities:
                    raise ValueError("历史绑定存在重复外部身份")
                identities.add(identity)
                tx.put("bindings/" + row["id"], {"subjectKey": subject, "generation": uuid.uuid4().hex,
                    "platform": row["platform"], "channelId": row["corp_id"], "externalUserId": row["wecom_user_id"],
                    "status": row["status"], "boundAt": row["bound_at"], "lastSeenAt": row["last_seen_at"]})
        import_legacy_companion(connection, tx)
        if "bot_outbox" in tables:
            for row in connection.execute("SELECT * FROM bot_outbox"):
                subject = subject_key(row["account_role"], row["account_id"], connection, allow_inactive=True)
                value = {"subjectKey": subject, "eventType": row["event_type"], "businessKey": row["business_key"],
                    "payload": json.loads(row["payload_json"]), "status": "pending" if row["status"] == "leased" else row["status"],
                    "attempts": row["attempts"], "nextAttemptAt": row["next_attempt_at"],
                    "createdAt": row["created_at"], "updatedAt": row["updated_at"]}
                if row["max_attempts"] != 8:
                    value["maxAttempts"] = row["max_attempts"]
                if row["sent_at"]:
                    value["sentAt"] = row["sent_at"]
                if row["status"] == "leased":
                    value["migrationInFlightAt"] = row["updated_at"]
                if row["last_error"]:
                    value["lastError"] = row["last_error"]
                tx.put("outbox/" + row["id"], value)
        now = datetime.now(UTC)
        if "bot_request_nonces" in tables:
            for row in connection.execute("SELECT * FROM bot_request_nonces WHERE expires_at >= ?", (int(now.timestamp()),)):
                tx.put("nonces/" + row["nonce_hash"], {"expiresAt": row["expires_at"]})
        # Existing codes/tokens have no generation; intentionally revoke them.
        # Raw credentials in historic action responses must not enter the WAL.
        if "bot_action_idempotency" in tables:
            for row in connection.execute("SELECT * FROM bot_action_idempotency"):
                tx.put("legacyRequestIds/" + hashlib.sha256(row["request_id"].encode()).hexdigest(),
                    {"expiresAt": (now + timedelta(days=7)).isoformat()})
                tx.put("legacyRequests/" + hashlib.sha256((row["scope"] + ":" + row["request_id"]).encode()).hexdigest(),
                    {"requestHash": row["request_hash"], "status": "expired_on_migration", "createdAt": row["created_at"],
                     "expiresAt": (now + timedelta(days=7)).isoformat()})
        cursor = connection.execute("SELECT COALESCE(MAX(id),0) FROM audit_logs").fetchone()[0]
        tx.put("control/auditCursor", cursor)
        tx.put("control/sqlMigration", {"fingerprint": fingerprint, "counts": counts,
            "at": now.isoformat(), "sourceAuditId": cursor})
    return counts


def migrate_extensions_to_json():
    from app.core.database import get_connection
    from app.core.config import settings
    from app.core.extension_state import checkpoint_state
    with get_connection() as db:
        db.execute("BEGIN IMMEDIATE")
        marker = db.execute("SELECT 1 FROM schema_migrations WHERE id=?", (MIGRATION_ID,)).fetchone()
        legacy = set(LEGACY_TABLES) & _tables(db)
        if marker and not legacy:
            audit = db.execute("SELECT after_data FROM audit_logs WHERE action='extensions.json_migrated' AND entity_type='database' AND entity_id='extensions' ORDER BY id DESC LIMIT 1").fetchone()
            expected = json.loads(audit[0]).get("fingerprint") if audit else None
            verify_migrated_state(expected)
            return
        if marker and legacy:
            raise RuntimeError("已取消的扩展表被重新创建，禁止自动覆盖 JSON")
        fingerprint = _fingerprint(db)
        if legacy:
            folder = Path(settings.database_path).resolve().parent / "migration-backups"
            folder.mkdir(parents=True, exist_ok=True)
            backup = folder / ("pre-json-" + datetime.now(UTC).strftime("%Y%m%dT%H%M%S") + ".db")
            source = sqlite3.connect(Path(settings.database_path).resolve().as_uri() + "?mode=ro", uri=True)
            target = sqlite3.connect(backup)
            try:
                source.backup(target)
                if target.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise RuntimeError("迁移前数据库备份校验失败")
            finally:
                target.close()
                source.close()
            backup.chmod(0o600)
        counts = import_legacy_extensions(fingerprint)
        checkpoint_state()
        # Children before the binding parent; no row is dropped before JSON fsync.
        for table in LEGACY_TABLES:
            if table in legacy:
                db.execute(f'DROP TABLE "{table}"')
        db.execute("CREATE INDEX IF NOT EXISTS idx_audit_extension_events ON audit_logs(action,entity_type,entity_id,id)")
        db.execute("INSERT INTO schema_migrations(id,applied_at) VALUES (?,?)", (MIGRATION_ID, datetime.now(UTC).isoformat()))
        db.execute("INSERT INTO audit_logs(actor_id,action,entity_type,entity_id,after_data,created_at) VALUES ('system','extensions.json_migrated','database','extensions',?,?)",
            (json.dumps({"tables": counts, "fingerprint": fingerprint, "revokedOldCodesAndSso": True}), datetime.now(UTC).isoformat()))
    return counts


@command
def verify_migrated_state(expected_fingerprint):
    from app.core.extension_state import StateUnavailable
    marker = current_state().get("control/sqlMigration")
    if not marker or not expected_fingerprint or marker.get("fingerprint") != expected_fingerprint:
        raise StateUnavailable("数据库已迁移但配套 JSON 状态缺失或不匹配，请恢复完整应用备份")
    return {"verified": True}


@command
def enforce_restore_fences():
    """A restored SQL backup must not reactivate a previously purged account."""
    from app.core.database import get_connection
    tx = current_state()
    disabled = 0
    revoked_codes = 0
    revoked_roles = 0
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        for key, tombstone in tx.scan("deletions/"):
            if tombstone["status"] != "purged":
                continue
            subject = key[10:]
            role, number = subject_identity(subject)
            row = connection.execute(f"SELECT id FROM {role}_accounts WHERE id=?", (number,)).fetchone()
            current_matches = row is not None and subject_key(
                role, number, connection, allow_inactive=True, allow_frozen=True,
            ) == subject
            aliases = {subject, *tombstone.get("aliases", [])}
            if current_matches:
                aliases.update(subject_aliases(subject))
            # Canonical grants restored from SQL must not revive a purged
            # generation, regardless of the old credential namespace.
            for alias in aliases:
                if alias.startswith("user:"):
                    _, user_id, generation = alias.split(":", 2)
                    revoked_roles += connection.execute(
                        "DELETE FROM user_administrator_roles WHERE user_id=? AND user_generation=?",
                        (user_id, generation),
                    ).rowcount
            for code_key, code in tx.scan("bindCodes/"):
                if code.get("subjectKey") in aliases or code.get("issuedBy") in aliases:
                    tx.delete(code_key)
                    revoked_codes += 1
            if not current_matches:
                continue
            connection.execute(f"UPDATE {role}_accounts SET status='disabled' WHERE id=?", (number,))
            connection.execute(f"DELETE FROM {role}_sessions WHERE {role}_account_id=?", (number,))
            disabled += 1
    return {"restoredAccountsDisabled": disabled, "restoredBindCodesRevoked": revoked_codes,
            "restoredAdministratorGrantsRevoked": revoked_roles}


@command
def deletion_summary(role, account_id):
    tx = current_state()
    subject = subject_key(role, account_id, allow_frozen=True, allow_inactive=True)
    aliases = subject_aliases(subject)
    records = {key: value for key, value in tx.scan("") if
        any(key.startswith("subjects/" + alias + "/") for alias in aliases) or
        (isinstance(value, dict) and value.get("subjectKey") in aliases and not key.startswith("deletions/"))}
    counts = {}
    for key in records:
        domain = key.split("/")[0]
        counts[domain] = counts.get(domain, 0) + 1
    digest = hashlib.sha256(json.dumps(records, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
    return {"subjectKey": subject, "counts": counts, "digest": digest}


@command
def freeze_subject(role, account_id, deletion_spec=None, *, expected_subject=None,
                   user_id=None, user_generation=None, management_record=None):
    from app.core.database import get_connection
    from app.core.extension_state import StateConflict
    from app.repositories.administrator_roles import is_administrator, management_actor
    from app.repositories.users import resolve_mapping
    from fastapi import HTTPException

    tx = current_state()
    try:
        with get_connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if management_record is not None:
                management_actor(connection, management_record)
            subject = subject_key(role, account_id, connection, allow_frozen=True, allow_inactive=True)
            account = connection.execute(f"SELECT * FROM {role}_accounts WHERE id=?", (account_id,)).fetchone()
            if expected_subject is not None and subject != expected_subject:
                raise StateConflict("目标账号代次已变化")
            if user_id is not None or user_generation is not None:
                if (account["user_id"], account["user_generation"]) != (user_id, user_generation):
                    raise StateConflict("目标用户代次已变化")
                resolve_mapping(user_id, user_generation, subject)
            if management_record is not None and is_administrator(role, account, connection):
                raise StateConflict("管理员账号受到保护")
    except (HTTPException, ValueError) as exc:
        raise StateConflict("管理会话或目标用户已变化，请重新预览") from exc
    intent = tx.get("deletions/" + subject, {"status": "deleting", "at": datetime.now(UTC).isoformat()})
    intent["aliases"] = sorted(subject_aliases(subject))
    if role == "student":
        from app.repositories.student_memory_graph_cache import remove_snapshot
        remove_snapshot(subject)
    if deletion_spec is not None:
        intent["deleteSpec"] = deletion_spec
    tx.put("deletions/" + subject, intent)
    aliases = subject_aliases(subject)
    for key, value in tx.scan("bindings/"):
        if value.get("subjectKey") in aliases:
            value["status"] = "revoked"
            value["generation"] = uuid.uuid4().hex
            tx.put(key, value)
    from app.repositories.bot_outbox import cancel_subject_events
    for alias in aliases:
        cancel_subject_events(alias, "account_deleted")
    for key, value in tx.scan("bindCodes/"):
        if value.get("issuedBy") in aliases:
            tx.delete(key)
    return subject


@command
def purge_subject(subject):
    from app.repositories.organizations import purge_user_records

    tx = current_state()
    if tx.get("deletions/" + subject) is None:
        raise ValueError("主体未进入删除流程")
    aliases = subject_aliases(subject)
    purge_user_records(tx, subject)
    # Collect before removing bindings: SSO only stores a binding reference,
    # and old receipts may contain binding fences without a subject field.
    binding_ids = {key[9:] for key, value in tx.scan("bindings/")
                   if value.get("subjectKey") in aliases}
    for key, value in tx.scan(""):
        if key.startswith("deletions/"):
            continue
        related = isinstance(value, dict) and (
            value.get("subjectKey") in aliases or value.get("issuedBy") in aliases
            or any(item in aliases for item in value.get("subjects", []))
            or (isinstance(value.get("event"), dict)
                and value["event"].get("subjectKey") in aliases)
            or value.get("bindingId") in binding_ids
            or (isinstance(value.get("lease"), dict) and value["lease"].get("bindingId") in binding_ids)
            or any(isinstance(binding, dict) and binding.get("id") in binding_ids
                   for binding in value.get("bindings", []))
        )
        if any(key.startswith("subjects/" + alias + "/") for alias in aliases) or related:
            if key.startswith("deferredAudits/"):
                audit_id = key.rsplit("/", 1)[-1]
                cancellation_key = "cancelledAudits/" + audit_id
                if tx.get(cancellation_key) is None:
                    event = value.get("event")
                    tx.put(cancellation_key, {
                        "auditId": int(value.get("auditId", audit_id)),
                        "action": value.get("action"),
                        "subjectKey": value.get("subjectKey") or (
                            event.get("subjectKey", subject) if isinstance(event, dict) else subject
                        ),
                        "reason": "subject_purged",
                        "createdAt": datetime.now(UTC).isoformat(),
                    })
            tx.delete(key)
    tx.put("deletions/" + subject, {"status": "purged", "at": datetime.now(UTC).isoformat()})
    if subject.startswith("student:"):
        from app.repositories.student_memory_graph_cache import remove_snapshot
        remove_snapshot(subject)
    # The command dispatcher checkpoints after committing this entire JSON
    # transaction; compaction must never precede the deletion's durable commit.
    tx.checkpoint_requested = True
    return True


@command
def maintenance():
    from app.core.database import get_connection
    from app.repositories.student_reflection import _prune
    from app.repositories.bot_outbox import prune_completed_events
    tx = current_state()
    now = datetime.now(UTC)
    now_iso = now.isoformat()
    count = 0
    # A restored checkpoint can carry completed tombstones while retained older
    # projections still need compaction. A durable marker refers to the commit
    # which requested it; an interrupted checkpoint remains retryable because
    # last_checkpoint has not reached that commit yet.
    completed = [(key, intent.get("at")) for key, intent in tx.scan("deletions/")
                 if intent.get("status") == "purged"]
    if completed:
        digest = hashlib.sha256(json.dumps(completed, sort_keys=True).encode()).hexdigest()
        compacted = tx.get("control/deletionCompaction", {})
        if compacted.get("digest") != digest or compacted.get("seq", 0) > tx.owner.last_checkpoint:
            tx.put("control/deletionCompaction", {"digest": digest, "seq": tx.owner.seq + 1})
            tx.checkpoint_requested = True
    for key, intent in tx.scan("deletions/"):
        if intent["status"] == "deleting" and intent.get("deleteSpec"):
            from app.repositories.user_deletion import delete_frozen_sql
            try:
                delete_frozen_sql(key[10:], intent["deleteSpec"])
            except Exception:
                # A changed ownership graph needs a fresh authorized preview.
                continue
            purge_subject(key[10:])
    subjects = set()
    for key, value in tx.scan(""):
        if key.startswith("subjects/"):
            subjects.add(key.split("/")[1])
        if isinstance(value, dict) and not key.startswith("deletions/"):
            for field in ("subjectKey", "issuedBy"):
                if isinstance(value.get(field), str):
                    subjects.add(value[field])
            subjects.update(item for item in value.get("subjects", []) if isinstance(item, str))
            for binding in value.get("bindings", []):
                if isinstance(binding, dict) and isinstance(binding.get("subjectKey"), str):
                    subjects.add(binding["subjectKey"])
    for subject in subjects:
        try:
            role, number = subject_identity(subject)
            same_generation = subject_key(role, number, allow_frozen=True, allow_inactive=True) == subject
        except ValueError:
            # Historical user:{id}:{generation} values are compatibility
            # aliases, not deletion subjects. The canonical tombstone owns
            # their cleanup; never persist an invalid alias tombstone here.
            if subject.startswith("user:"):
                continue
            same_generation = False
        if not same_generation:
            if tx.get("deletions/" + subject) is None:
                tx.put("deletions/" + subject, {"status": "deleting", "at": now_iso})
            purge_subject(subject)
            continue
        if tx.get("deletions/" + subject) is not None:
            # Keep a still-frozen SQL deletion intent for authorized recovery;
            # never rebuild personal projections beneath an existing fence.
            continue
        _prune(subject)
    for key, value in tx.scan(""):
        if key.startswith("bindCodes/") and (value.get("usedAt", now_iso) < (now - timedelta(days=1)).isoformat() or
                (value["expiresAt"] != "never" and value["expiresAt"] < now_iso)):
            tx.delete(key)
        if key.startswith(("nonces/", "sso/", "requests/", "quotas/", "legacyRequestIds/", "legacyRequests/")):
            expiry = value.get("expiresAt")
            expired = expiry is not None and ((isinstance(expiry, int) and expiry < int(now.timestamp())) or
                (isinstance(expiry, str) and expiry != "never" and expiry < now_iso))
            if expired:
                tx.delete(key)
        if key.startswith("receipts/") and (now - datetime.fromisoformat(value["at"])).total_seconds() > 3600:
            tx.delete(key)
        if key.startswith("sessionIntents/"):
            if value["status"] == "pending" and value["leaseUntil"] < now_iso:
                value["status"] = "aborted"
                tx.put(key, value)
            if value["status"] == "aborted":
                with get_connection() as connection:
                    for role in ("student", "teacher"):
                        connection.execute(f"DELETE FROM {role}_sessions WHERE token_hash=?", (key[15:],))
            if value["expiresAt"] < now_iso:
                tx.delete(key)
        if key.startswith("pendingAudits/"):
            with get_connection() as connection:
                connection.execute("BEGIN IMMEDIATE")
                if not connection.execute("SELECT 1 FROM audit_logs WHERE entity_type='json_audit' AND entity_id=?", (key,)).fetchone():
                    connection.execute("INSERT INTO audit_logs(actor_id,action,entity_type,entity_id,after_data,created_at) VALUES (?,?,'json_audit',?,?,?)",
                        (value["actorId"], value["action"], key, json.dumps(value["details"], ensure_ascii=False), value["at"]))
            tx.delete(key)
            count += 1
    prune_completed_events()
    return {"auditsFlushed": count}


@command
def backup_application_state():
    """Capture SQLite and a JSON checkpoint while both writers are fenced."""
    import os
    import zipfile
    from app.core.config import settings
    from app.core.database import get_connection
    owner = current_state().owner
    root = state_root()
    folder = root.parent / "application-backups"
    folder.mkdir(exist_ok=True)
    name = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f") + "-" + uuid.uuid4().hex[:8]
    database_copy = folder / (name + ".db.tmp")
    bundle = folder / (name + ".zip")
    partial = folder / (name + ".zip.tmp")
    try:
        with get_connection() as guard:
            guard.execute("BEGIN IMMEDIATE")
            owner.checkpoint()
            source = sqlite3.connect(Path(settings.database_path).resolve().as_uri() + "?mode=ro", uri=True)
            destination = sqlite3.connect(database_copy)
            try:
                source.backup(destination)
                if destination.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise RuntimeError("应用备份数据库校验失败")
            finally:
                source.close()
                destination.close()
            pointer = json.loads((root / "current.json").read_bytes())
            checkpoint = root / "checkpoints" / pointer["generation"]
            with zipfile.ZipFile(partial, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                archive.write(database_copy, "app.db")
                archive.write(root / "current.json", "extensions-json/current.json")
                for path in checkpoint.iterdir():
                    if path.is_file():
                        archive.write(path, "extensions-json/checkpoints/" + checkpoint.name + "/" + path.name)
                archive.write(root.parent / "extension-deletions.json", "extension-deletions.json")
                archive.write(root.parent / "cognitive-privacy-erasures.json", "cognitive-privacy-erasures.json")
                from app.repositories.cognitive_sequence import referenced_files
                for path in referenced_files(owner):
                    archive.write(path, "extensions-json/" + path.relative_to(root).as_posix())
                archive.writestr("backup.json", json.dumps({"schemaVersion": 1, "jsonSeq": owner.seq,
                    "auditId": guard.execute("SELECT COALESCE(MAX(id),0) FROM audit_logs").fetchone()[0],
                    "createdAt": datetime.now(UTC).isoformat()}, separators=(",", ":")))
            with partial.open("r+b") as stream:
                os.fsync(stream.fileno())
            partial.chmod(0o600)
            os.replace(partial, bundle)
        return {"path": str(bundle), "jsonSeq": owner.seq}
    finally:
        database_copy.unlink(missing_ok=True)
        partial.unlink(missing_ok=True)
