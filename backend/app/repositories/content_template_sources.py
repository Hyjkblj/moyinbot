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
    account = connection.execute("SELECT id,name,student_no,status,account_kind FROM student_accounts WHERE id=? AND status='active' AND account_kind='normal'", (account_id,)).fetchone()
    version = connection.execute(
        """SELECT v.*,f.owner_id,f.description,f.name AS flow_name FROM flow_versions v JOIN flows f ON f.id=v.flow_id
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


def identity_values(identity, definitions):
    values = {}
    for definition in definitions:
        name = definition["name"]
        if definition.get("qualifiers"):
            continue
        if name in {"学生姓名", "本人姓名", "姓名"}:
            values[name] = {"status": "resolved", "type": "text", "value": identity["account"]["name"], "sourceDescription": "当前学生账号"}
        if name in {"学生学号", "学号", "学籍号"}:
            values[name] = {"status": "resolved", "type": "text", "value": identity["account"]["student_no"], "sourceDescription": "当前学生账号"}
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
    target = {"student_account_id": identity["account"]["id"],
              "owner_id": identity["version"]["owner_id"],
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
        size += len(q.canonical(row).encode())
        if len(items) >= 48 or size > 48 * 1024:
            complete = False
            break
        items.append(row)
    return items, complete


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
