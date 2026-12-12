"""Reference-only comparison progress retained across audit claims."""
import json
from contextlib import closing

from app.core.database import get_connection
from app.core.extension_state import command, current_state
from app.repositories.memory_candidate_supports import candidate_epoch
from app.repositories.memory_consistency import _active_attempt, snapshot


@command(read_only=True)
def progress_epoch(job_id):
    """The epoch recorded with the last saved page, used as the commit precondition."""
    with closing(get_connection()) as connection:
        data = snapshot(connection, job_id)
    if data is None:
        return None
    return current_state().get(_key(data["subject"], job_id), {}).get("epoch")


@command(read_only=True)
def candidate_epoch_for(job_id):
    with closing(get_connection()) as connection:
        data = snapshot(connection, job_id)
        if data is None:
            return None
        return candidate_epoch(data["subject"])


def _epoch(subject):
    return candidate_epoch(subject)


def _key(subject, job_id):
    return f"subjects/{subject}/memoryAgent/consistencyProgress/{job_id}"


@command(read_only=True)
def read_progress(job_id, attempt):
    with closing(get_connection()) as connection:
        data = snapshot(connection, job_id)
        if not _active_attempt(data, attempt) or data["policy"].get("schemaVersion") != 3:
            return None
        from app.repositories.memory_consistency_confirmations import _confirmed_items
        data["payload"] = data["row"]["payload_snapshot"]
        data["confirmations"] = _confirmed_items(connection, data["row"]["submission_id"],
                                                data["row"]["node_instance_id"], data["fingerprint"])
        epoch = _epoch(data["subject"])
        state = current_state().get(_key(data["subject"], job_id), {})
        if (state.get("epoch"), state.get("fingerprint")) != (epoch, data["fingerprint"]):
            state = {}
        return {"data": data, "epoch": epoch, "state": state}


@command
def save_progress(job_id, attempt, fingerprint, epoch, progress):
    connection = get_connection()
    try:
        data = snapshot(connection, job_id)
        if (not _active_attempt(data, attempt) or data["fingerprint"] != fingerprint
                or _epoch(data["subject"]) != epoch):
            return False
        current_state().put(_key(data["subject"], job_id), {
            **progress, "epoch": epoch, "fingerprint": fingerprint,
        })
        # Mirror the owner-issued epoch into SQL so the final transaction can
        # reject a stale comparison without an owner round trip under its lock.
        row = connection.execute("SELECT snapshot_json FROM audit_jobs WHERE id=?", (job_id,)).fetchone()
        if row is not None:
            merged = json.loads(row["snapshot_json"])
            merged["v3"] = {**(merged.get("v3") or {}), "epoch": epoch}
            connection.execute("UPDATE audit_jobs SET snapshot_json=? WHERE id=?",
                               (json.dumps(merged, ensure_ascii=False, sort_keys=True), job_id))
            connection.commit()
        return True
    finally:
        connection.close()


@command
def clear_progress(subject, job_id):
    current_state().delete(_key(subject, job_id))
