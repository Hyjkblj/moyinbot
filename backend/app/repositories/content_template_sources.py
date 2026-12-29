"""Identity and formal OA Memory projection for dynamic display only."""
import json
from contextlib import closing

from app.core.database import get_connection
from app.core.extension_state import current_state, subject_key
from app.domain.content_templates import template_sources
from app.repositories import memory_agent_queries as q
from app.repositories.flow_roster import assert_student_roster_access
from app.repositories.flow_runtime_state import version_config
from app.repositories.memory_consistency_sources import _approved_source, _project


def access(connection, account_id, version_id, target, *, visible=False, instance_id=None):
    account = connection.execute("SELECT id,name,student_no,status,account_kind,user_id,user_generation FROM student_accounts WHERE id=? AND status='active' AND account_kind='normal'", (account_id,)).fetchone()
    version = connection.execute(
        """SELECT v.*,f.owner_id,f.publisher_user_id,f.publisher_user_generation,
                  f.description,f.name AS flow_name FROM flow_versions v JOIN flows f ON f.id=v.flow_id
           WHERE v.id=? AND v.status IN ('published','disabled') AND f.status='published' AND f.kind='normal'""", (version_id,)).fetchone()
    if account is None or version is None:
        raise PermissionError("动态内容不存在或无权访问")
    assert_student_roster_access(connection, version["flow_id"], account_id)
    config = version_config(connection, version_id)
    sources = template_sources(config, version["description"])
    if target not in sources:
        raise KeyError("未启用动态内容")
    if visible and target != "_flow":
        instance_clause = "i.id=? AND " if instance_id is not None else ""
        params = (instance_id, account_id, version_id, target) if instance_id is not None else (account_id, version_id, target)
        node = connection.execute(
            f"""SELECT n.status FROM node_instances n JOIN flow_instances i ON i.id=n.flow_instance_id
               WHERE {instance_clause}i.student_account_id=? AND i.flow_version_id=? AND n.node_key=?""", params).fetchone()
        if node is None or node["status"] in {"locked", "scheduled", "skipped"}:
            raise PermissionError("当前节点尚不可查看")
    subject = subject_key("student", account_id, connection)
    return {"account": dict(account), "version": dict(version), "subject": subject,
            "source": sources[target]["source"], "sourceHash": sources[target]["sourceHash"], "target": target}


def access_user(connection, instance_id, user_id, user_generation, target, *, visible=False):
    """Resolve dynamic content for a bound canonical user without a legacy student FK."""
    row = connection.execute(
        """SELECT i.id AS instance_id, i.flow_version_id, i.student_account_id,
                  v.flow_id, f.owner_id, f.publisher_user_id, f.publisher_user_generation,
                  v.status AS version_status,
                  f.description, f.name AS flow_name,
                  r.name AS receiver_name,
                  t.name AS teacher_name, t.employee_no,
                  a.name AS student_name, a.student_no
             FROM flow_instances i
             JOIN flow_versions v ON v.id=i.flow_version_id
             JOIN flows f ON f.id=v.flow_id
             JOIN flow_roster_entries r ON r.id=i.assignment_id AND r.flow_id=f.id
             LEFT JOIN teacher_accounts t ON t.user_id=i.receiver_user_id
                  AND t.user_generation=i.receiver_user_generation AND t.status='active'
             LEFT JOIN student_accounts a ON a.id=i.student_account_id
                  AND a.user_id=i.receiver_user_id AND a.user_generation=i.receiver_user_generation
                  AND a.status='active' AND a.account_kind='normal'
            WHERE i.id=? AND i.receiver_user_id=? AND i.receiver_user_generation=?
              AND r.receiver_user_id=? AND r.receiver_user_generation=?
              AND r.status='active' AND r.binding_state='bound'
              AND v.status IN ('published','disabled') AND f.status='published' AND f.kind='normal'
              AND (t.id IS NOT NULL OR a.id IS NOT NULL)""",
        (instance_id, user_id, user_generation, user_id, user_generation),
    ).fetchone()
    if row is None:
        raise PermissionError("动态内容不存在或无权访问")
    if visible and target != "_flow":
        node = connection.execute(
            "SELECT status FROM node_instances WHERE flow_instance_id=? AND node_key=?",
            (instance_id, target),
        ).fetchone()
        if node is None or node["status"] in {"locked", "scheduled", "skipped"}:
            raise PermissionError("当前节点尚不可查看")
    config = version_config(connection, row["flow_version_id"])
    definitions = template_sources(config, row["description"] or "")
    if target not in definitions:
        raise KeyError("未启用动态内容")
    from app.repositories.users import resolve_user_subject

    account = {
        "id": row["student_account_id"] if row["student_name"] is not None else None,
        "name": row["student_name"] or row["teacher_name"] or row["receiver_name"],
        "student_no": row["student_no"], "employee_no": row["employee_no"],
        "user_id": user_id, "user_generation": user_generation,
        "account_type": "student" if row["student_name"] is not None else "user",
    }
    version = {"id": row["flow_version_id"], "flow_id": row["flow_id"],
               "owner_id": row["owner_id"],
               "publisher_user_id": row["publisher_user_id"],
               "publisher_user_generation": row["publisher_user_generation"],
               "flow_name": row["flow_name"]}
    subject = resolve_user_subject(user_id, user_generation)["subjectKey"]
    return {"account": account, "version": version, "subject": subject,
            "source": definitions[target]["source"], "sourceHash": definitions[target]["sourceHash"],
            "target": target, "instanceId": row["instance_id"]}


def identity_values(identity, definitions):
    values = {}
    for definition in definitions:
        name = definition["name"]
        if definition.get("qualifiers"):
            continue
        if name in {"学生姓名", "本人姓名", "姓名"}:
            values[name] = {"status": "resolved", "type": "text", "value": identity["account"]["name"], "sourceDescription": "当前用户账号"}
        number = identity["account"].get("student_no")
        if name in {"学生学号", "学号", "学籍号"} and isinstance(number, str) and number:
            values[name] = {"status": "resolved", "type": "text", "value": number, "sourceDescription": "当前学生账号"}
    return values


def _scope(subject, record):
    _, user, generation = subject.split(":", 2)
    return {"taskId": "content-template", "operationId": "content-template", "taskKind": "extract", "purpose": "memory_extraction",
            "subject": {"userId": user, "accountGeneration": generation}, "authorizedSessionRefs": record.get("sourceSessionRefs", []),
            "sourceWatermarks": record.get("sourceWatermarks", {}), "callBudget": {"maxCalls": 1, "maxReferences": 64, "maxResultBytes": 32768}}


def candidate(connection, identity, ref):
    subject = identity["subject"]
    record = current_state().get(f"subjects/{subject}/memories/{ref}")
    if not record or record.get("sourceType") != "business_event" or record.get("status") not in {"active", "proposed"}:
        return None
    content = record.get("content")
    if not isinstance(content, dict) or content.get("category") not in {"entity", "fact"}:
        return None
    if (record.get("validUntil") and record["validUntil"] <= q.now()) or (record.get("validFrom") and record["validFrom"] > q.now()):
        return None
    scope = _scope(subject, record)
    verified = q.memory_record(scope, ref)
    if not verified or not verified.get("evidenceVerified"):
        return None
    evidence = q.collect_evidence(scope, record["evidenceRefs"], record["sourceSessionRefs"])
    target = {"student_account_id": identity["account"]["id"], "owner_id": identity["version"]["owner_id"],
              "publisher_user_id": identity["version"].get("publisher_user_id"),
              "publisher_user_generation": identity["version"].get("publisher_user_generation"),
              "submission_id": "content-template-no-submission", "node_instance_id": "content-template-no-node"}
    rows = []
    for item in evidence.values():
        event = item["event"]
        if event["eventType"] not in {"flow.node_submitted", "flow.document_fragment"}:
            return None
        source = _approved_source(connection, target, event["sourceRef"])
        if source is None:
            return None
        # Respect score visibility: answer-sheet/private grade fields are not
        # repurposed as display memories without their dedicated grade policy.
        if source[0].get("kind") == "answer_sheet":
            return None
        rows.append((event, source))
    if not rows:
        return None
    item = _project(content, rows[0][1][0])
    if item is None or len(q.canonical(item)) > 6000:
        return None
    from app.repositories.memory_document_sources import FRAGMENT_TYPE, source_description
    descriptions = [source_description(event) for event, _ in rows if event["eventType"] == FRAGMENT_TYPE]
    row = rows[0][1][1]
    source_refs = sorted({(event["sourceRef"]["flowId"], event["sourceRef"]["nodeKey"]) for event, _ in rows})
    return {**item, "ref": ref, "label": item.get("fieldLabel", item["label"]),
            "context": row["flow_title"] + " / " + str(item.get("context", "")),
            "sourceDescription": "来源于本人流程「" + row["flow_title"] + "」" + (" · " + "；".join(descriptions) if descriptions else ""),
            "sourceLocations": source_refs, "qualifiers": content.get("qualifiers", {}),
            "fingerprint": q.digest([record, verified.get("sourceVersions"),
                                      [[event, dict(source[1])] for event, source in rows]]),
            "validUntil": record.get("validUntil")}


def read_candidates(connection, identity):
    from app.repositories.memory_consistency_sources import read_global_variable_collection
    if identity["account"].get("id") is None:
        return _unified_candidates(connection, identity)
    target = {"student_account_id": identity["account"]["id"],
              "owner_id": identity["version"]["owner_id"],
              "publisher_user_id": identity["version"].get("publisher_user_id"),
              "publisher_user_generation": identity["version"].get("publisher_user_generation"),
              "flow_id": identity["version"]["flow_id"],
              "submission_id": "content-template-no-submission",
              "node_instance_id": "content-template-no-node"}
    collection = read_global_variable_collection(connection, identity["subject"], target, purpose="content_display")
    items = []
    complete = collection["complete"]
    size = 0
    for item in collection["items"]:
        row = {**item, "ref": item["memoryRef"],
               "context": item.get("flowTitle", "") + " / " + item.get("nodeTitle", ""),
               "sourceDescription": "来源于本人已通过的流程记录",
               "fingerprint": q.digest([collection["snapshotFingerprint"], item])}
        size += len(q.canonical(row))
        if len(items) >= 48 or size > 48 * 1024:
            complete = False
            break
        items.append(row)
    if len(items) < 48 and size <= 48 * 1024:
        unified, unified_complete = _unified_candidates(connection, identity)
        for row in unified:
            size += len(q.canonical(row))
            if len(items) >= 48 or size > 48 * 1024:
                complete = False
                break
            items.append(row)
        complete = complete and unified_complete
    return items, complete


def _unified_candidates(connection, identity):
    """Read unified-task memories without requiring a legacy flow Session file."""
    account = identity["account"]
    user_id = account.get("user_id")
    generation = account.get("user_generation")
    if not isinstance(user_id, str) or not isinstance(generation, str):
        return [], True
    subject = identity["subject"]
    tx = current_state()
    rows = []
    complete = True
    for key, record in tx.scan(f"subjects/{subject}/memories/"):
        if (not isinstance(record, dict) or record.get("sourceType") not in {"business_event", "unified_task_extraction"}
                or record.get("status") not in {"active", "proposed"}):
            continue
        content = record.get("content")
        sessions = record.get("sourceSessionRefs")
        refs = record.get("evidenceRefs")
        digests = record.get("evidenceDigests")
        if (not isinstance(content, dict) or content.get("category") not in {"entity", "fact"}
                or (content.get("category") == "entity"
                    and (content.get("entityType") == "moyin_form_submission"
                         or record.get("entityGraph", {}).get("projectionRole") == "source_anchor"))
                or not isinstance(sessions, list) or not sessions
                or not all(isinstance(item, str) and item.startswith("unified-task-") for item in sessions)
                or not isinstance(refs, list) or not refs or not isinstance(digests, dict)):
            continue
        verified = []
        for ref in refs:
            event = tx.get(f"subjects/{subject}/unifiedMemory/events/{ref}")
            if (not isinstance(event, dict) or event.get("eventId") != ref
                    or event.get("subjectUserId") != user_id
                    or event.get("subjectGeneration") != generation
                    or event.get("actorUserId") != user_id
                    or event.get("eventType") != "task.completed"
                    or event.get("taskRelation") != "receiver"
                    or event.get("acceptanceKind") != "self_submitted"
                    or ref not in digests):
                verified = []
                break
            verified.append(event)
        if not verified:
            continue
        flow = verified[0]
        row = connection.execute(
            """SELECT n.node_key, n.status AS node_status, n.attempt_no,
                      i.id AS instance_id, i.status AS instance_status, i.completed_at,
                      i.receiver_user_id, i.receiver_user_generation,
                      v.id AS version_id, v.config_snapshot, v.status AS version_status,
                      f.id AS flow_id, f.name AS flow_title, f.status AS flow_status,
                      f.authoring_mode, f.kind, s.payload_snapshot, s.status AS submission_status
               FROM node_submissions s
               JOIN node_instances n ON n.id=s.node_instance_id
               JOIN flow_instances i ON i.id=n.flow_instance_id
               JOIN flow_versions v ON v.id=i.flow_version_id
               JOIN flows f ON f.id=v.flow_id
               WHERE s.id=? AND s.attempt_no=? AND n.id=?
                 AND i.id=? AND v.id=? AND f.id=?""",
            (flow.get("submissionId"), flow.get("attemptNo"), flow.get("nodeInstanceId"),
             flow.get("instanceId"), flow.get("taskVersionId"), flow.get("taskId")),
        ).fetchone()
        if (row is None or row["submission_status"] != "approved" or row["node_status"] != "approved"
                or row["instance_status"] != "completed" or not row["completed_at"]
                or row["version_status"] not in {"published", "disabled"}
                or row["flow_status"] != "published" or row["authoring_mode"] != "simple"
                or row["kind"] != "normal" or row["receiver_user_id"] != user_id
                or row["receiver_user_generation"] != generation):
            continue
        try:
            config = json.loads(row["config_snapshot"])
            node = next(node for node in config["nodes"] if node["id"] == row["node_key"])
        except (TypeError, ValueError, KeyError, StopIteration):
            continue
        item = _project(content, node)
        if item is None:
            continue
        item = {**item, "ref": key.rsplit("/", 1)[-1], "label": item.get("fieldLabel", item["label"]),
                "context": row["flow_title"], "sourceDescription": "来源于本人已通过的流程记录",
                "flowTitle": row["flow_title"], "nodeTitle": node.get("title") or row["node_key"],
                "submittedAt": row["submitted_at"],
                "sourceLocations": [(row["flow_id"], row["node_key"])],
                "fingerprint": q.digest([record, verified]),
                "memoryRef": key.rsplit("/", 1)[-1],
                "revision": record.get("version", 1), "status": record["status"],
                "memoryType": record.get("memoryType"), "memoryKind": content["category"],
                "validFrom": record.get("validFrom"), "validUntil": record.get("validUntil"),
                "sourceRefs": sessions, "sourceVersions": record.get("sourceVersions", []),
                "evidenceRefs": refs}
        rows.append(item)
    return rows, complete


def allowed_candidates(definition, candidates):
    result = []
    for item in candidates:
        allowed = True
        for key, value in definition.get("qualifiers", {}).items():
            if key == "sourceFlowId":
                allowed &= all(location[0] == value for location in item["sourceLocations"])
            elif key == "sourceNodeId":
                allowed &= all(location[1] == value for location in item["sourceLocations"])
            else:
                allowed &= isinstance(item.get("qualifiers"), dict) and item["qualifiers"].get(key) == value
        if allowed:
            result.append(item["ref"])
    return result
