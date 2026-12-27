"""Resource-authorized manual review queues and approvals."""
import logging

from app.core.database import get_connection
from app.domain.workflow_runtime import node_by_key
from app.repositories.branch_state import sync_branch_states
from app.repositories.file_reviews import has_manual_review, review_stage
from app.repositories.flow_authorization import current_flow_reviewer
from app.repositories.flow_roster import assert_student_roster_access, student_roster_match_sql
from app.repositories.flow_runtime_state import version_config
from app.services.security import utc_now_iso

logger = logging.getLogger(__name__)


class ManualReviewConflict(ValueError):
    pass


def reviewer_authorized_for_flow(flow: dict, reviewer: dict, *, organization_scope=None, connection=None) -> bool:
    """Return whether the current unified user may review through the flow ACL."""
    if not isinstance(reviewer, dict):
        return False
    if connection is not None:
        reviewer = current_flow_reviewer(connection, reviewer)
        if reviewer is None:
            return False
    user_id, generation = reviewer.get("userId"), reviewer.get("userGeneration")
    if not isinstance(user_id, str) or not user_id or not isinstance(generation, str) or not generation:
        return False
    if (flow.get("publisher_user_id"), flow.get("publisher_user_generation")) == (user_id, generation):
        return True
    if flow.get("visibility") != "organization":
        return False
    import json

    from app.repositories import organizations
    try:
        configured = json.loads(flow.get("visibility_org_ids_json") or "[]")
        if not isinstance(configured, list) or not all(isinstance(item, str) for item in configured):
            return False
        allowed = set(configured)
    except (TypeError, ValueError, json.JSONDecodeError):
        return False
    if not allowed or not reviewer.get("userId") or not reviewer.get("userGeneration"):
        return False
    scope = organization_scope if organization_scope is not None else organizations.scope(user_id, generation)
    member_orgs = set(scope.get("directIds", []))
    if flow.get("include_descendants"):
        member_orgs.update(scope.get("ancestorIds", []))
    return bool(member_orgs & allowed)


def _version(connection, version_id, node_key, teacher_id, reviewer=None):
    actor = current_flow_reviewer(connection, reviewer, legacy_owner_key=teacher_id)
    if actor is None:
        raise KeyError(version_id)
    version = connection.execute(
        """SELECT v.*, f.owner_id, f.publisher_user_id, f.publisher_user_generation,
                  f.visibility, f.visibility_org_ids_json, f.include_descendants
           FROM flow_versions v JOIN flows f ON f.id = v.flow_id
           WHERE v.id = ? AND (
             v.status = 'published' OR
             (v.status = 'preview' AND EXISTS (
               SELECT 1 FROM flow_preview_sessions p JOIN teacher_accounts a ON a.id=p.teacher_account_id
               WHERE p.flow_version_id = v.id AND a.user_id=? AND a.user_generation=?
                   AND a.status='active' AND p.status = 'active' AND p.expires_at > ?)))""",
        (version_id, actor['userId'], actor['userGeneration'], utc_now_iso()),
    ).fetchone()
    if version is None:
        raise KeyError(version_id)
    if version['status'] == 'published' and not reviewer_authorized_for_flow(dict(version), actor, connection=connection):
        raise KeyError(version_id)
    config = version_config(connection, version_id)
    node = node_by_key(config, node_key)
    if not has_manual_review(node):
        raise ValueError('该节点不是人工审核节点')
    return version, config, node


def list_manual_reviews(version_id, node_key, teacher_id, reviewer=None):
    with get_connection() as connection:
        connection.execute('BEGIN IMMEDIATE')
        version, config, node = _version(connection, version_id, node_key, teacher_id, reviewer)
        if version['status'] == 'preview':
            students = connection.execute(
                """SELECT a.id AS roster_id, a.name, a.student_no, i.id AS instance_id
                   FROM flow_preview_sessions p JOIN student_accounts a ON a.id = p.preview_student_account_id
                   JOIN flow_instances i ON i.id = p.flow_instance_id WHERE p.flow_version_id = ?""",
                (version_id,),
            ).fetchall()
        else:
            students = connection.execute(
                f"""SELECT r.id AS roster_id, COALESCE(a.name, t.name, r.name) AS name,
                          COALESCE(r.student_no, a.student_no, t.employee_no, '') AS student_no,
                          i.id AS instance_id
                   FROM flow_roster_entries r
                   LEFT JOIN student_accounts a ON {student_roster_match_sql()} AND a.account_kind = 'normal'
                   LEFT JOIN teacher_accounts t ON t.user_id = r.receiver_user_id
                        AND t.user_generation = r.receiver_user_generation AND t.status = 'active'
                   LEFT JOIN flow_instances i ON i.flow_version_id = ? AND (
                       i.student_account_id = a.id
                       OR (r.binding_state = 'bound' AND i.assignment_id = r.id
                           AND i.receiver_user_id = r.receiver_user_id
                           AND i.receiver_user_generation = r.receiver_user_generation)
                   )
                   WHERE r.flow_id = ? AND r.status = 'active' ORDER BY student_no""",
                (version_id, version['flow_id']),
            ).fetchall()
        result = []
        for student in students:
            instance_id = student['instance_id']
            row = None
            if instance_id:
                sync_branch_states(connection, instance_id, config)
                row = connection.execute('SELECT n.id, n.status, s.id AS submission_id FROM node_instances n LEFT JOIN node_submissions s ON s.node_instance_id = n.id AND s.attempt_no = n.attempt_no WHERE n.flow_instance_id = ? AND n.node_key = ?', (instance_id, node_key)).fetchone()
            stage = review_stage(connection, row['submission_id']) if row else None
            result.append({
                'id': student['roster_id'], 'name': student['name'], 'studentNo': student['student_no'],
                'nodeInstanceId': row['id'] if row else None,
                'status': row['status'] if row else 'locked',
                'canReview': bool(row and row['status'] == 'reviewing' and stage == 'manual'),
            })
        return {'title': node['title'], 'requirement': node.get('requirement', ''), 'students': result}


def _context(connection, node_instance_id, teacher_id, reviewer=None):
    row = connection.execute(
        """SELECT n.*, i.flow_version_id, i.student_account_id,
                  i.receiver_user_id, i.receiver_user_generation,
                  COALESCE(a.name, t.name, r.name) AS name,
                  COALESCE(a.student_no, t.employee_no, r.student_no, '') AS student_no
           FROM node_instances n JOIN flow_instances i ON i.id = n.flow_instance_id
           LEFT JOIN student_accounts a ON a.id = i.student_account_id
           LEFT JOIN teacher_accounts t ON t.user_id = i.receiver_user_id
                AND t.user_generation = i.receiver_user_generation AND t.status = 'active'
           LEFT JOIN flow_roster_entries r ON r.id = i.assignment_id
                AND r.flow_id = (SELECT flow_id FROM flow_versions WHERE id = i.flow_version_id)
           WHERE n.id = ?""",
        (node_instance_id,),
    ).fetchone()
    if row is None:
        raise KeyError(node_instance_id)
    version, config, node = _version(connection, row['flow_version_id'], row['node_key'], teacher_id, reviewer)
    if row['student_account_id'] is not None:
        assert_student_roster_access(connection, version['flow_id'], row['student_account_id'])
    else:
        from app.repositories.receiver_files import assert_receiver_assignment

        assert_receiver_assignment(
            connection, node_instance_id,
            str(row['receiver_user_id']), str(row['receiver_user_generation']),
        )
    sync_branch_states(connection, row['flow_instance_id'], config)
    status = connection.execute('SELECT status FROM node_instances WHERE id = ?', (node_instance_id,)).fetchone()['status']
    return row, config, node, status


def _capture_review_after_commit(row, status, submission_id, review_id, reviewed_at):
    if status not in {"approved", "rejected"}:
        return
    try:
        from app.repositories.memory_flow_sessions import capture_review_transition
        if row["student_account_id"] is None:
            capture_review_transition(
                None, str(row["id"]), str(submission_id), review_id, "teacher", status, reviewed_at,
                user_id=str(row["receiver_user_id"]),
                user_generation=str(row["receiver_user_generation"]),
            )
        else:
            capture_review_transition(int(row["student_account_id"]), str(row["id"]), str(submission_id),
                                      review_id, "teacher", status, reviewed_at)
    except Exception:
        logger.exception("File review committed; Memory Session review capture failed (%s)", review_id)


def get_manual_review(node_instance_id, teacher_id, reviewer=None):
    from app.repositories.file_reviews import file_review_detail
    with get_connection() as connection:
        connection.execute('BEGIN IMMEDIATE')
        row, config, node, status = _context(connection, node_instance_id, teacher_id, reviewer)
        return file_review_detail(connection, row, config, node, status)


def approve_manual_review(node_instance_id, teacher_id, evidence_hash, remark, feedback_revision, source_node_key, source_remark, reviewer=None, operation_id=None):
    from app.repositories.file_reviews import decide_file_review
    with get_connection() as connection:
        connection.execute('BEGIN IMMEDIATE')
        row, config, node, status = _context(connection, node_instance_id, teacher_id, reviewer)
        decision, submission_id, review_id, reviewed_at = decide_file_review(
            connection, row, config, node, status, teacher_id, evidence_hash, remark, feedback_revision, True, operation_id,
            reviewer=reviewer,
        )
    _capture_review_after_commit(row, decision, submission_id, review_id, reviewed_at)
    return decision == "approved"


def reject_manual_source(node_instance_id, teacher_id, evidence_hash, feedback_revision, source_node_key, source_remark, reviewer=None, operation_id=None):
    from app.repositories.file_reviews import decide_file_review
    with get_connection() as connection:
        connection.execute('BEGIN IMMEDIATE')
        row, config, node, status = _context(connection, node_instance_id, teacher_id, reviewer)
        decision, submission_id, review_id, reviewed_at = decide_file_review(
            connection, row, config, node, status, teacher_id, evidence_hash, source_remark, feedback_revision, False, operation_id,
            reviewer=reviewer,
        )
    _capture_review_after_commit(row, decision, submission_id, review_id, reviewed_at)
    return decision == "approved"
