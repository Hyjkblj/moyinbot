"""Bounded, query-only projections for the web assistant; no runtime advancement."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from collections import defaultdict, deque
from contextlib import contextmanager
from datetime import UTC, datetime

from app.core.database import get_connection
from app.domain.file_review_steps import step_kind
from app.domain.form_fields import normalize_form_fields
from app.domain.workflow_runtime import pending_node_status
from app.repositories.assistant_scope import MEMBER_INSTANCE, MEMBERS, publisher_scope
from app.repositories.assistant_scope import actor as resolve_actor
from app.repositories.file_reviews import has_manual_review
from app.repositories.flow_runtime_state import effective_deadline, version_config
from app.repositories.personal_filling import _web_identity
from app.repositories.published_node_parameters import apply_node_parameters

NODE_STATUS_LABELS = {
    "locked": "尚未解锁", "scheduled": "尚未开放", "available": "可填写",
    "draft": "草稿待提交", "in_progress": "进行中", "submitted": "已提交",
    "reviewing": "审核中", "approved": "已通过", "rejected": "已退回",
    "audit_error": "审核异常", "expired": "已截止", "skipped": "已跳过",
}
EXPORT_STATUS_LABELS = {
    "pending": "等待导出", "running": "导出中", "completed": "导出完成",
    "failed": "导出失败", "expired": "导出文件已过期",
}


class AssistantAccessError(KeyError):
    pass


class AssistantContextConflict(ValueError):
    pass


class AssistantQueryUnavailable(RuntimeError):
    pass


def fingerprint(value: object) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


@contextmanager
def readonly():
    deadline = time.monotonic() + 2.0
    try:
        with get_connection() as db:
            db.execute("PRAGMA query_only=ON")
            db.execute("PRAGMA busy_timeout=500")
            db.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
            db.execute("BEGIN")
            yield db, deadline
    except sqlite3.OperationalError as exc:
        raise AssistantQueryUnavailable("任务摘要暂不可用，请稍后重试") from exc


def _bounded(text: object, maximum: int = 4000) -> str:
    value = str(text or "")
    if len(value) > maximum:
        return value[:maximum] + "\n[内容已截取，仅解释可见部分]"
    return value


def _owned_flow(db, flow_id: str, teacher_id: int):
    owner = resolve_actor(db, teacher_id) if isinstance(teacher_id, dict) else teacher_id
    predicate, params = publisher_scope(owner)
    row = db.execute(f"""SELECT f.id,f.name,f.draft_config,f.updated_at,f.status FROM flows f
        WHERE f.id=? AND {predicate} AND f.kind='normal' AND f.status!='archived'""",
                     (flow_id, *params)).fetchone()
    if row is None:
        raise AssistantAccessError("当前流程不存在或无权访问")
    return row


def _owned_version(db, version_id: str, teacher_id: int):
    owner = resolve_actor(db, teacher_id) if isinstance(teacher_id, dict) else teacher_id
    predicate, params = publisher_scope(owner)
    row = db.execute(f"""SELECT v.*,f.name AS flow_name FROM flow_versions v
        JOIN flows f ON f.id=v.flow_id WHERE v.id=? AND v.status='published'
        AND {predicate} AND f.kind='normal' AND f.status!='archived'""",
                     (version_id, *params)).fetchone()
    if row is None:
        raise AssistantAccessError("当前发布版本不存在或无权访问")
    return row


def _routes(config, rows, redo):
    """Pure equivalent of route visibility; input rows are bulk-read once."""
    nodes = {node["id"]: node for node in config["nodes"]}
    statuses = {row["node_key"]: row["status"] for row in rows}
    choices = {row["node_key"]: json.loads(row["branch_payload"]).get("branchId")
               for row in rows if row["branch_payload"] and row["status"] == "approved"}
    incoming, outgoing = defaultdict(list), defaultdict(list)
    for edge in config.get("edges", []):
        if edge["source"] not in nodes or edge["target"] not in nodes:
            raise AssistantQueryUnavailable("流程分支结构需要核对")
        incoming[edge["target"]].append(edge)
        outgoing[edge["source"]].append(edge)
    degrees = {key: len(incoming[key]) for key in nodes}
    queue = deque(key for key in nodes if degrees[key] == 0)
    reachable, ready = {}, set()
    while queue:
        key = queue.popleft()
        parents = set()
        for edge in incoming[key]:
            source = edge["source"]
            if not reachable[source]:
                continue
            if (nodes[source].get("kind") == "branch" and source in choices
                    and edge.get("sourcePort") != f"branch:{choices[source]}"):
                continue
            parents.add(source)
        reachable[key] = not incoming[key] or bool(parents)
        parent_ok = (any(statuses.get(source) == "approved" for source in parents)
                     if nodes[key].get("kind") == "or_gate"
                     else all(statuses.get(source) == "approved" for source in parents))
        if reachable[key] and parent_ok:
            ready.add(key)
        for edge in outgoing[key]:
            degrees[edge["target"]] -= 1
            if degrees[edge["target"]] == 0:
                queue.append(edge["target"])
    if len(reachable) != len(nodes):
        raise AssistantQueryUnavailable("流程分支结构需要核对")
    ready -= {row["target_node_key"] for row in redo
              if statuses.get(row["source_node_key"]) != "approved"}
    return {key for key, value in reachable.items() if not value}, ready


def teacher_summary(version_id: str, teacher_id: int, node_key: str | None = None) -> dict:
    with readonly() as (db, deadline):
        version = _owned_version(db, version_id, teacher_id)
        config = version_config(db, version_id)
        nodes = {node["id"]: node for node in config["nodes"]}
        if node_key is not None and node_key not in nodes:
            raise AssistantAccessError("当前节点不属于此版本")
        result = {"flowId": version["flow_id"], "versionId": version_id,
                  "flowName": version["flow_name"], "asOf": datetime.now(UTC).isoformat(),
                  "complete": False, "unavailableReason": None,
                  **{key: None for key in ("participantCount", "completedCount", "inProgressCount",
                     "notEnteredCount", "manualReviewItemCount", "manualReviewStudentCount")},
                  "actions": [{"id": "open-flow", "kind": "open_flow", "label": "打开流程",
                               "flowId": version["flow_id"]}]}
        if len(nodes) > 200:
            result["unavailableReason"] = "当前流程超过摘要规模上限，请进入原进度页面查看"
            return result
        roster = db.execute(MEMBERS + " SELECT DISTINCT member_key AS id FROM members WHERE flow_id=? LIMIT 5001",
                            (version["flow_id"],)).fetchall()
        instances = db.execute(MEMBERS + f""" SELECT DISTINCT i.* FROM flow_instances i
            JOIN members m ON m.flow_id=? AND {MEMBER_INSTANCE}
            WHERE i.flow_version_id=?
            AND NOT EXISTS(SELECT 1 FROM flow_preview_sessions p WHERE p.flow_instance_id=i.id)
            LIMIT 5001""", (version["flow_id"], version_id)).fetchall()
        if len(roster) > 5000 or len(instances) > 5000:
            result["unavailableReason"] = "当前名单超过摘要规模上限，请进入原进度页面查看"
            return result
        active = {row["id"] for row in roster}
        current = [row for row in instances if row["status"] in {"in_progress", "completed"}]
        completed = sum(row["status"] == "completed" for row in current)
        result.update(participantCount=len(active), completedCount=completed,
                      inProgressCount=len(current) - completed, notEnteredCount=len(active) - len(current))
        branch_keys = [key for key, node in nodes.items() if node.get("kind") == "branch"]
        branch_sql = ",".join("?" for _ in branch_keys) or "NULL"
        # Only branch choices are read. Form submission answers never enter this projection.
        rows = db.execute(MEMBERS + f""" SELECT DISTINCT n.*,m.member_key AS receiver_key,s.id AS submission_id,
            CASE WHEN n.node_key IN ({branch_sql}) THEN s.payload_snapshot ELSE NULL END AS branch_payload,
            ar.status AS run_status,ar.step_index,ar.steps_json
            FROM node_instances n JOIN flow_instances i ON i.id=n.flow_instance_id
            JOIN members m ON m.flow_id=? AND {MEMBER_INSTANCE}
            LEFT JOIN node_submissions s ON s.node_instance_id=n.id AND s.attempt_no=n.attempt_no
                AND s.attempt_no>n.attempt_reset_no
            LEFT JOIN audit_runs ar ON ar.submission_id=s.id
            WHERE i.flow_version_id=? AND i.status='in_progress'
            AND NOT EXISTS(SELECT 1 FROM flow_preview_sessions p WHERE p.flow_instance_id=i.id)
            LIMIT 50001""", (*branch_keys, version["flow_id"], version_id)).fetchall()
        if len(rows) > 50000:
            result["unavailableReason"] = "当前节点实例超过摘要规模上限，人工待审核数量暂不可用"
            return result
        redo = db.execute("""SELECT d.* FROM node_redo_dependencies d
            JOIN flow_instances i ON i.id=d.flow_instance_id WHERE i.flow_version_id=?
            LIMIT 50001""", (version_id,)).fetchall()
        if len(redo) > 50000:
            result["unavailableReason"] = "当前依赖关系超过摘要规模上限"
            return result
        by_instance, redo_by_instance = defaultdict(list), defaultdict(list)
        for row in rows:
            by_instance[row["flow_instance_id"]].append(row)
        for row in redo:
            redo_by_instance[row["flow_instance_id"]].append(row)
        review_students, count, review_keys = set(), 0, set()
        for instance_id, instance_rows in by_instance.items():
            if time.monotonic() > deadline:
                result["unavailableReason"] = "摘要查询超时，人工待审核数量暂不可用"
                return result
            skipped, ready = _routes(config, instance_rows, redo_by_instance[instance_id])
            for row in instance_rows:
                key = row["node_key"]
                node = nodes.get(key, {})
                if (node_key is not None and key != node_key) or key in skipped or key not in ready:
                    continue
                if (not has_manual_review(node)
                        or row["status"] != "reviewing" or row["run_status"] != "active"):
                    continue
                steps = json.loads(row["steps_json"])
                index = row["step_index"]
                if isinstance(index, int) and 0 <= index < len(steps) and step_kind(steps[index]) == "manual":
                    count += 1
                    review_students.add(row["receiver_key"])
                    review_keys.add(key)
        result.update(complete=True, manualReviewItemCount=count,
                      manualReviewStudentCount=len(review_students))
        for key in sorted(review_keys):
            result["actions"].append({"id": "review-" + key, "kind": "open_review_queue",
                                      "label": "审核：" + _bounded(nodes[key].get("title"), 80),
                                      "versionId": version_id, "nodeKey": key})
        return result


def teacher_flow_list(teacher_id: int, offset: int = 0, limit: int = 20) -> dict:
    """A page of effective published versions, including completed versions.

    Counts use the current exact registered roster. Reading this list never enters
    instances or advances runtime state, and costs three queries per nonempty page.
    """
    if not 0 <= offset <= 10000 or not 1 <= limit <= 50:
        raise ValueError("流程列表分页参数无效")
    with readonly() as (db, deadline):
        owner = resolve_actor(db, teacher_id) if isinstance(teacher_id, dict) else teacher_id
        predicate, params = publisher_scope(owner)
        versions = db.execute(f"""SELECT f.id AS flow_id,f.name,v.id AS version_id,
            v.version_no,v.published_at FROM flows f JOIN flow_versions v ON v.flow_id=f.id
            WHERE {predicate} AND f.kind='normal' AND f.status!='archived' AND v.status='published'
            ORDER BY v.published_at DESC,v.id ASC LIMIT ? OFFSET ?""",
            (*params, limit + 1, offset)).fetchall()
        page = versions[:limit]
        if not page:
            return {"items": [], "hasMore": False, "asOf": datetime.now(UTC).isoformat()}
        flow_ids = sorted({row["flow_id"] for row in page})
        version_ids = [row["version_id"] for row in page]
        flow_marks = ",".join("?" for _ in flow_ids)
        version_marks = ",".join("?" for _ in version_ids)
        roster = db.execute(MEMBERS + f""" SELECT flow_id,COUNT(DISTINCT member_key) AS participant_count
            FROM members WHERE flow_id IN ({flow_marks}) GROUP BY flow_id""", flow_ids).fetchall()
        instances = db.execute(MEMBERS + f""" SELECT i.flow_version_id,
            COUNT(DISTINCT CASE WHEN i.status='completed' THEN m.member_key END) AS completed_count,
            COUNT(DISTINCT CASE WHEN i.status='in_progress' THEN m.member_key END) AS in_progress_count
            FROM flow_instances i JOIN flow_versions v ON v.id=i.flow_version_id
            JOIN members m ON m.flow_id=v.flow_id AND {MEMBER_INSTANCE}
            WHERE i.flow_version_id IN ({version_marks}) AND i.status IN ('in_progress','completed')
              AND NOT EXISTS(SELECT 1 FROM flow_preview_sessions p WHERE p.flow_instance_id=i.id)
            GROUP BY i.flow_version_id""", version_ids).fetchall()
        if time.monotonic() > deadline:
            raise AssistantQueryUnavailable("流程列表查询超时，请稍后重试")
        roster_counts = {row["flow_id"]: row["participant_count"] for row in roster}
        instance_counts = {row["flow_version_id"]: row for row in instances}
        items = []
        for row in page:
            counts = instance_counts.get(row["version_id"])
            participant = roster_counts.get(row["flow_id"], 0)
            completed = counts["completed_count"] if counts else 0
            in_progress = counts["in_progress_count"] if counts else 0
            items.append({"flowId": row["flow_id"], "versionId": row["version_id"],
                          "flowName": row["name"], "versionNo": row["version_no"],
                          "publishedAt": row["published_at"], "participantCount": participant,
                          "completedCount": completed, "inProgressCount": in_progress,
                          "notEnteredCount": participant - completed - in_progress})
        return {"items": items, "hasMore": len(versions) > limit, "asOf": datetime.now(UTC).isoformat()}


def _node_material(node: dict) -> dict:
    return {"title": _bounded(node.get("title"), 200), "kind": node.get("kind"),
            "requirement": _bounded(node.get("requirement")),
            "content": _bounded(node.get("content")),
            "fields": [{"id": field["id"], "label": field["label"], "type": field["type"],
                        "required": field.get("required", False)}
                       for field in normalize_form_fields(node.get("infoFields", []))[:20]]}


def task_snapshot(context: dict, audience: str, account_id: int, *, user_id: str | None = None,
                  user_generation: str | None = None) -> dict:
    """Each call re-authorizes and supplies no arbitrary student/teacher identities."""
    with readonly() as (db, _deadline):
        try:
            owner = resolve_actor(db, account_id, user_id, user_generation)
        except (ValueError, KeyError) as exc:
            raise AssistantAccessError("账号主体已失效") from exc
        if (not isinstance(owner, dict) and context["kind"] != "general"
                and ((context["kind"] == "student_node") != (audience == "student"))):
            raise AssistantAccessError("当前凭据无权访问该任务上下文")
        kind = owner["accountType"] if isinstance(owner, dict) else audience
        table = "student_accounts" if kind == "student" else "teacher_accounts"
        account = db.execute(f"SELECT created_at FROM {table} WHERE id=? AND status='active'",
                             (account_id,)).fetchone()
        if account is None:
            raise AssistantAccessError("账号已失效")
        identity = ["user", user_id, user_generation] if isinstance(owner, dict) else [audience, account_id, account["created_at"]]
        if context["kind"] == "general":
            result = {"material": {}, "facts": [], "actions": [], "scope": {"kind": "general"}}
        elif context["kind"] == "student_node":
            row = _web_identity(db, context["nodeInstanceId"], account_id,
                                **({"user_id": user_id, "user_generation": user_generation} if user_id else {}))
            if row["instance_status"] not in {"in_progress", "completed"}:
                raise AssistantAccessError("当前流程实例已失效")
            config = version_config(db, row["version_id"])
            nodes = {node["id"]: node for node in config["nodes"]}
            if len(nodes) > 200:
                raise AssistantQueryUnavailable("当前流程超过 Chat 上下文规模上限")
            node = nodes.get(row["node_key"])
            if node is None:
                raise AssistantAccessError("当前节点不存在")
            branch_keys = [key for key, value in nodes.items() if value.get("kind") == "branch"]
            branch_sql = ",".join("?" for _ in branch_keys) or "NULL"
            runtime = db.execute(f"""SELECT n.node_key,n.status,
                CASE WHEN n.node_key IN ({branch_sql}) THEN s.payload_snapshot ELSE NULL END AS branch_payload
                FROM node_instances n LEFT JOIN node_submissions s
                    ON s.node_instance_id=n.id AND s.attempt_no=n.attempt_no
                WHERE n.flow_instance_id=? LIMIT 201""", (*branch_keys, row["instance_id"])).fetchall()
            if len(runtime) > 200:
                raise AssistantQueryUnavailable("当前节点实例超过 Chat 上下文规模上限")
            redo = db.execute("""SELECT source_node_key,target_node_key FROM node_redo_dependencies
                WHERE flow_instance_id=? LIMIT 1001""", (row["instance_id"],)).fetchall()
            if len(redo) > 1000:
                raise AssistantQueryUnavailable("当前依赖关系超过 Chat 上下文规模上限")
            skipped, ready = _routes(config, runtime, redo)
            if row["node_key"] in skipped:
                raise AssistantAccessError("当前节点不在已选分支")
            # Locked future nodes are not a route to material from inaccessible tasks.
            if row["node_status"] in {"locked", "scheduled", "skipped"}:
                raise AssistantAccessError("当前节点尚不可访问")
            valid_fields = {field["id"] for field in normalize_form_fields(node.get("infoFields", []))}
            field_ids = context.get("fieldIds") or []
            if not set(field_ids) <= valid_fields:
                raise AssistantContextConflict("字段不属于当前节点")
            flow = db.execute("SELECT name FROM flows WHERE id=?", (row["flow_id"],)).fetchone()
            facts = [{"id": "node-status", "label": "当前节点状态",
                      "value": NODE_STATUS_LABELS.get(row["node_status"], "状态待核对"),
                      "basis": "本次读取的当前节点状态"}]
            deadline = effective_deadline(db, row["instance_id"], row["version_id"], row["node_key"])
            available = pending_node_status(row["node_key"] in ready, node.get("startAt"), deadline,
                                            datetime.now(UTC), kind=node.get("kind", "form"))
            if available == "scheduled" and row["node_status"] not in {"reviewing", "approved", "rejected"}:
                raise AssistantAccessError("当前节点尚未开放")
            facts.append({"id": "node-deadline", "label": "提交截止时间",
                          "value": deadline or "当前节点未配置截止时间", "basis": "当前节点的有效截止配置"})
            material = {"flowName": flow["name"], "node": _node_material(node)}
            visible_statuses = {item["node_key"]: item["status"] for item in runtime}
            notices = [candidate for key, candidate in nodes.items()
                       if candidate.get("kind") == "announcement" and key not in skipped
                       and visible_statuses.get(key) == "approved" and key != row["node_key"]]
            if notices:
                material["readNotices"] = [_node_material(candidate) for candidate in notices[:5]]
                material["noticesTruncated"] = len(notices) > 5
            review = _student_review(db, row, node)
            if review:
                material["review"] = review
            # The current student form remains mounted; no enterFlow navigation here.
            actions = []
            for field_id in field_ids:
                actions.append({"id": "field-" + field_id, "kind": "locate_field", "label": "定位字段",
                                "fieldId": field_id})
            if row["node_status"] in {"rejected", "audit_error", "reviewing", "approved"}:
                actions.append({"id": "review-detail", "kind": "open_review_detail",
                                "label": "查看审核详情", "nodeInstanceId": row["node_instance_id"]})
            result = {"material": material, "facts": facts, "actions": actions,
                      "scope": {**row, "configHash": fingerprint(config), "review": review},
                      "referencesAllowed": node.get("kind") == "form" and row["node_key"] in ready
                          and available == "available"
                          and row["node_status"] in {"available", "draft", "in_progress", "rejected"}}
        elif context["kind"] == "teacher_flow":
            flow = _owned_flow(db, context["flowId"], owner)
            if context["scope"] == "published_version":
                version = _owned_version(db, context["versionId"], owner)
                if version["flow_id"] != flow["id"]:
                    raise AssistantAccessError("版本不属于当前流程")
                config = version_config(db, version["id"])
                version_label = "发布版本 " + str(version["version_no"])
            else:
                config = json.loads(flow["draft_config"])
                apply_node_parameters(db, flow["id"], config)
                version_label = "已保存草稿"
            nodes = config.get("nodes", [])
            if context.get("nodeKey"):
                nodes = [node for node in nodes if node["id"] == context["nodeKey"]]
                if not nodes:
                    raise AssistantAccessError("当前节点不属于此配置")
            result = {"material": {"flowName": flow["name"], "version": version_label,
                                     "nodes": [_node_material(node) for node in nodes[:20]],
                                     "truncated": len(nodes) > 20},
                      "facts": [], "actions": [{"id": "open-flow", "kind": "open_flow",
                        "label": "打开当前流程", "flowId": flow["id"]}],
                      "scope": {"flow": dict(flow), "configHash": fingerprint(config)}}
        else:
            flow_predicate, flow_params = publisher_scope(owner)
            if isinstance(owner, dict):
                job_predicate = "((j.owner_user_id=? AND j.owner_user_generation=?) OR (j.owner_user_id IS NULL AND j.teacher_id=?))"
                job_params = (user_id, user_generation, account_id if owner["accountType"] == "teacher" else None)
            else:
                job_predicate, job_params = "j.owner_user_id IS NULL AND j.teacher_id=?", (account_id,)
            row = db.execute(f"""SELECT j.id,j.status,j.created_at,j.finished_at,j.version_id,f.id AS flow_id
                FROM material_export_jobs j JOIN flow_versions v ON v.id=j.version_id
                JOIN flows f ON f.id=v.flow_id WHERE j.id=? AND {job_predicate}
                AND {flow_predicate} AND f.kind='normal' AND f.status!='archived'""",
                             (context["jobId"], *job_params, *flow_params)).fetchone()
            if row is None:
                raise AssistantAccessError("导出任务不存在或无权访问")
            # Raw exporter exceptions can contain paths; supply only safe status explanations.
            status = row["status"]
            status_label = EXPORT_STATUS_LABELS.get(status, "状态待核对")
            result = {"material": {"exportStatus": status_label,
                        "explanation": "导出失败，请在原任务中检查并重试" if status == "failed" else "以原任务实际状态为准"},
                      "facts": [{"id": "export-status", "label": "导出状态", "value": status_label,
                                 "basis": "本人的当前导出任务"}],
                      "actions": [{"id": "exports", "kind": "open_export_tasks", "label": "打开导出任务"}],
                      "scope": dict(row)}
        result["identity"] = identity
        return result


def _student_review(db, identity: dict, node: dict) -> list[dict]:
    """Only current-submission published feedback and existing safe student summaries."""
    current = db.execute("""SELECT s.id AS submission_id,n.id,n.attempt_no,
        j.status AS audit_job_status,j.attempt_count AS audit_attempt_count,
        j.result_json AS audit_result_json,j.cancellation_reason AS audit_cancellation_reason
        FROM node_instances n LEFT JOIN node_submissions s
            ON s.node_instance_id=n.id AND s.attempt_no=n.attempt_no AND s.attempt_no>n.attempt_reset_no
        LEFT JOIN audit_jobs j ON j.submission_id=s.id AND j.step_index IS NULL
        WHERE n.id=?""", (identity["node_instance_id"],)).fetchone()
    if current is None or current["submission_id"] is None:
        return []
    from app.domain.file_review_steps import structured_steps
    from app.repositories.file_reviews import review_stage
    from app.repositories.flow_instances import _audit_summary, _file_step_audit
    status = identity["node_status"]
    if has_manual_review(node) and status == "reviewing" and review_stage(db, current["submission_id"]) == "manual":
        audit = None
    else:
        audit = (_file_step_audit(db, current, status) if structured_steps(node)
                 else _audit_summary(current, status, node))
    result = [{"kind": "audit", "remark": _bounded(audit["reason"], 2000)}] if audit and audit.get("reason") else []
    # Context rows tie published remarks to the current submission, never draft feedback.
    remarks = db.execute("""SELECT f.remark,f.created_at FROM audit_manual_feedback f
        JOIN audit_manual_feedback_context c ON c.feedback_id=f.id WHERE c.submission_id=?
        AND f.node_instance_id=? ORDER BY f.created_at DESC,f.revision DESC LIMIT 3""",
                         (current["submission_id"], identity["node_instance_id"])).fetchall()
    result.extend({"kind": "published-feedback", "remark": _bounded(row["remark"], 2000),
                   "publishedAt": row["created_at"]} for row in remarks if row["remark"])
    return result
