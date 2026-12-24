import json
from dataclasses import dataclass
from graphlib import TopologicalSorter
from typing import Any

from app.repositories.flow_roster import student_roster_match_sql
from app.core.database import get_connection
from app.repositories.flow_assets import get_node_template
from app.repositories.flow_runtime_state import version_config
from app.domain.workflow_runtime import incoming_nodes, node_by_key
from app.repositories.answer_sheet_grades import (
    answer_sheet_condition_form_values,
    calculate_answer_sheet_grade,
)
from app.repositories.answer_sheet_keys import get_version_answer_key
from app.repositories.review_step_exports import ReviewStepExport, get_review_step_exports
from app.repositories.manual_reviews import reviewer_authorized_for_flow
from app.domain.memory_consistency import private_submission

CURRENT_SUBMISSION_STATUSES = ("reviewing", "approved", "rejected", "audit_error")


class TeacherNodeExportError(ValueError):
    pass


class TeacherNodeExportConflictError(TeacherNodeExportError):
    pass


@dataclass(frozen=True)
class TeacherNodeExportFile:
    content_type: str
    original_name: str
    page_count: int
    size_bytes: int
    storage_key: str


@dataclass(frozen=True)
class TeacherNodeExportStudent:
    audit_job_status: str | None
    audit_params: dict[str, Any]
    audit_result: dict[str, Any]
    attempt_no: int | None
    files: tuple[TeacherNodeExportFile, ...]
    grade: dict[str, Any]
    name: str
    payload: dict[str, Any]
    roster_entry_id: int
    student_no: str
    submission_status: str | None
    submitted_at: str | None
    template_downloaded_at: str | None
    review_steps: tuple[ReviewStepExport, ...] = ()


@dataclass(frozen=True)
class TeacherNodeExportSelection:
    answer_key: dict[str, Any] | None
    flow_name: str
    node: dict[str, Any]
    students: tuple[TeacherNodeExportStudent, ...]


@dataclass(frozen=True)
class TeacherVersionExportSelection:
    flow_name: str
    nodes: tuple[TeacherNodeExportSelection, ...]


def published_version_for_reviewer(flow_id: str, reviewer: dict[str, Any]) -> str:
    """Resolve the latest published version visible to an owner or ACL reviewer."""
    with get_connection() as connection:
        row = connection.execute(
            """SELECT f.*, v.id AS version_id
               FROM flows f
               JOIN flow_versions v ON v.flow_id=f.id AND v.status='published'
               WHERE f.id=? AND f.kind='normal' AND f.status!='archived'
               ORDER BY v.version_no DESC LIMIT 1""",
            (flow_id,),
        ).fetchone()
        if row is None:
            raise KeyError(flow_id)
        flow = dict(row)
        reviewer = {**reviewer, "accountId": reviewer.get("accountId", reviewer.get("id"))}
        if not reviewer_authorized_for_flow(flow, reviewer):
            raise KeyError(flow_id)
        return str(row["version_id"])


def get_version_submission_export(
    version_id: str, teacher_id: int, *, reviewer: dict[str, Any] | None = None,
) -> TeacherVersionExportSelection:
    with get_connection() as connection:
        connection.execute("BEGIN")
        version = connection.execute(
            """
            SELECT v.config_snapshot, f.name
            FROM flow_versions v JOIN flows f ON f.id = v.flow_id
            WHERE v.id = ? AND v.status = 'published'
              AND (f.owner_id = ? OR (? IS NOT NULL AND f.visibility = 'organization'))
            """,
            (version_id, str(teacher_id), reviewer.get("accountId") if reviewer else None),
        ).fetchone()
        if version is None:
            raise KeyError(version_id)
        if reviewer is not None:
            flow = connection.execute(
                "SELECT owner_id,visibility,visibility_org_ids_json FROM flows WHERE id=(SELECT flow_id FROM flow_versions WHERE id=?)",
                (version_id,),
            ).fetchone()
            if flow is None or not reviewer_authorized_for_flow(dict(flow), reviewer):
                raise KeyError(version_id)
        config = version_config(connection, version_id)
        visible_nodes = [node for node in config["nodes"] if not private_submission(node)]
    # Register snapshot order first, then dependencies, for stable sibling ordering.
    predecessors = incoming_nodes(config)
    sorter = TopologicalSorter()
    for node_key in predecessors:
        sorter.add(node_key)
    for node_key, parents in predecessors.items():
        sorter.add(node_key, *parents)
    node_keys = [key for key in sorter.static_order() if any(node["id"] == key for node in visible_nodes)]
    return TeacherVersionExportSelection(
        flow_name=str(version["name"]),
        nodes=tuple(
            get_node_submission_export(version_id, node_key, teacher_id, reviewer=reviewer)
            for node_key in node_keys
        ),
    )


def _json_object(value: object) -> dict[str, Any]:
    if not isinstance(value, str) or not value:
        return {}
    parsed = json.loads(value)
    return parsed if isinstance(parsed, dict) else {}


def get_node_submission_export(
    version_id: str,
    node_key: str,
    teacher_id: int,
    roster_entry_ids: tuple[int, ...] | None = None,
    *, grade_only: bool = False, reviewer: dict[str, Any] | None = None,
) -> TeacherNodeExportSelection:
    with get_connection() as connection:
        connection.execute("BEGIN")
        version = connection.execute(
            """
            SELECT v.flow_id, v.config_snapshot, f.name
            FROM flow_versions v
            JOIN flows f ON f.id = v.flow_id
            WHERE v.id = ? AND v.status = 'published'
              AND (
                f.owner_id = ?
                OR (? IS NOT NULL AND f.visibility = 'organization')
              )
            """,
            (version_id, str(teacher_id), reviewer.get("accountId") if reviewer else None),
        ).fetchone()
        if version is None:
            raise KeyError(version_id)
        if reviewer is not None and str(version["flow_id"]):
            flow = connection.execute(
                "SELECT owner_id, visibility, visibility_org_ids_json FROM flows WHERE id=?",
                (version["flow_id"],),
            ).fetchone()
            if flow is None:
                raise KeyError(version_id)
            reviewer = {**reviewer, "accountId": reviewer.get("accountId", reviewer.get("id"))}
            if not reviewer_authorized_for_flow(dict(flow), reviewer):
                raise KeyError(version_id)

        config = version_config(connection, version_id)
        try:
            node = node_by_key(config, node_key)
        except KeyError as exc:
            raise TeacherNodeExportError("所选节点不属于当前发布版本") from exc
        if grade_only and node.get("kind") != "answer_sheet":
            raise KeyError(node_key)
        if private_submission(node) and not grade_only:
            raise KeyError(node_key)

        template = get_node_template(connection, version["flow_id"], node)
        roster_filter = ""
        roster_params: tuple[int, ...] = ()
        if roster_entry_ids is not None:
            if not roster_entry_ids:
                raise TeacherNodeExportError("请至少选择一名学生")
            placeholders = ", ".join("?" for _ in roster_entry_ids)
            roster_filter = f" AND r.id IN ({placeholders})"
            roster_params = roster_entry_ids

        rows = connection.execute(
            f"""
            SELECT r.id AS roster_entry_id,
                   COALESCE(r.student_no, a.student_no, t.employee_no, '') AS student_no,
                   COALESCE(r.name, a.name, t.name) AS name, i.id AS flow_instance_id,
                   s.id AS submission_id, s.status AS submission_status,
                   s.submitted_at, s.payload_snapshot,
                   n.attempt_no,
                   j.status AS audit_job_status, j.result_json,
                   j.effective_params_json,
                   COALESCE(e.downloaded_at, re.downloaded_at) AS template_downloaded_at
            FROM flow_roster_entries r
            LEFT JOIN student_accounts a
              ON {student_roster_match_sql()}
             AND a.account_kind = 'normal'
            LEFT JOIN teacher_accounts t
              ON t.user_id = r.receiver_user_id AND t.user_generation = r.receiver_user_generation
             AND t.status = 'active'
            LEFT JOIN flow_instances i
              ON i.flow_version_id = ? AND (
                  (r.binding_state = 'legacy' AND i.student_account_id = a.id)
                  OR (r.binding_state = 'bound' AND (a.id IS NOT NULL OR t.id IS NOT NULL)
                      AND i.assignment_id = r.id
                      AND i.receiver_user_id = r.receiver_user_id
                      AND i.receiver_user_generation = r.receiver_user_generation)
              )
            LEFT JOIN node_instances n
              ON n.flow_instance_id = i.id AND n.node_key = ?
            LEFT JOIN node_submissions s
              ON s.node_instance_id = n.id AND s.attempt_no = n.attempt_no
             AND s.status IN (?, ?, ?, ?)
            LEFT JOIN audit_jobs j ON j.submission_id = s.id AND j.step_index IS NULL
            LEFT JOIN node_template_download_events e
              ON e.node_instance_id = n.id
             AND e.template_asset_id = ?
             AND e.student_account_id = a.id
            LEFT JOIN receiver_template_download_events re
              ON re.node_instance_id = n.id
             AND re.template_asset_id = ?
             AND re.receiver_user_id = r.receiver_user_id
             AND re.receiver_user_generation = r.receiver_user_generation
            WHERE r.flow_id = ? AND r.status = 'active'{roster_filter}
            ORDER BY student_no
            """,
            (
                version_id,
                node_key,
                *CURRENT_SUBMISSION_STATUSES,
                template['id'] if template else None,
                template['id'] if template else None,
                version["flow_id"],
                *roster_params,
            ),
        ).fetchall()

        if roster_entry_ids is not None:
            requested_ids = set(roster_entry_ids)
            selected_ids = {int(row["roster_entry_id"]) for row in rows}
            if selected_ids != requested_ids:
                raise TeacherNodeExportConflictError("学生名单已发生变化，请刷新后重新选择")

        submission_ids = [str(row["submission_id"]) for row in rows if row["submission_id"]]
        review_steps = get_review_step_exports(connection, submission_ids, node)
        files_by_submission: dict[str, list[TeacherNodeExportFile]] = {}
        if submission_ids:
            from app.repositories.effective_files import effective_files
            from app.repositories.submission_files import rows as submission_file_rows

            for submission_id in submission_ids:
                for file_row in effective_files(
                    connection, submission_file_rows(connection, submission_id, order="display_order, created_at, id"),
                ):
                    files_by_submission.setdefault(str(file_row["submission_id"]), []).append(
                        TeacherNodeExportFile(
                            content_type=str(file_row["content_type"]),
                            original_name=str(file_row["original_name"]),
                            page_count=int(file_row["page_count"]),
                            size_bytes=int(file_row["size_bytes"]),
                            storage_key=str(file_row["storage_key"]),
                        )
                    )
        answer_key = (
            get_version_answer_key(connection, version_id, node_key)["gradingKey"]
            if node.get("kind") == "answer_sheet"
            else None
        )

        students = tuple(
            TeacherNodeExportStudent(
                audit_job_status=str(row["audit_job_status"]) if row["audit_job_status"] and not grade_only else None,
                audit_params={} if grade_only else _json_object(row["effective_params_json"]),
                audit_result={} if grade_only else _json_object(row["result_json"]),
                attempt_no=int(row["attempt_no"]) if row["submission_id"] else None,
                files=() if grade_only else tuple(files_by_submission.get(str(row["submission_id"]), [])),
                grade=calculate_answer_sheet_grade(
                    node, answer_key, _json_object(row["payload_snapshot"]) if row["submission_id"] else None,
                    connection=connection, submission_id=row["submission_id"],
                    form_values=answer_sheet_condition_form_values(
                        connection, str(row["flow_instance_id"]), config
                    ) if row["flow_instance_id"] else {},
                ) or {},
                review_steps=() if grade_only else review_steps.get(str(row["submission_id"]), ()),
                name=str(row["name"]),
                payload={} if node.get("kind") == "answer_sheet" else _json_object(row["payload_snapshot"]),
                roster_entry_id=int(row["roster_entry_id"]),
                student_no=str(row["student_no"]),
                submission_status=(
                    str(row["submission_status"]) if row["submission_status"] else None
                ),
                submitted_at=str(row["submitted_at"]) if row["submitted_at"] else None,
                template_downloaded_at=(
                    str(row["template_downloaded_at"])
                    if row["template_downloaded_at"]
                    else None
                ),
            )
            for row in rows
        )
    return TeacherNodeExportSelection(
        answer_key=None if node.get("kind") == "answer_sheet" else answer_key,
        flow_name=str(version["name"]),
        node=dict(node),
        students=students,
    )
