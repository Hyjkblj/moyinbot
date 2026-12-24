"""Ordered file review state; all transitions use the caller's transaction."""
import hashlib
import json
import uuid

from app.domain.memory_consistency import SCRIPT_ID as CONSISTENCY_SCRIPT_ID

from app.domain.node_assets import asset_entries

from app.domain.workflow_runtime import node_by_key
from app.domain.file_review_steps import legacy_manual_steps, step_kind, structured_steps
from app.services.security import utc_now_iso
from app.services.notification_events import enqueue_review_event


def has_manual_review(node):
    # Explicit manual steps are the approval mapping for both file and confirmation
    # nodes. Do not infer privacy from the node kind here: a file node without a
    # manual step stays automatic, while a configured manual step is a deliberate
    # publisher decision to let an authorized reviewer see the material.
    if node.get('kind') in {'file', 'confirmation'} and any(
        step_kind(step) == 'manual' for step in node.get('fileReviewSteps', [])
    ):
        return True
    return bool(legacy_manual_steps(node))


def review_stage(connection, submission_id):
    run = connection.execute(
        """SELECT * FROM audit_runs WHERE submission_id = :submission
           AND NOT EXISTS (
               SELECT 1 FROM audit_jobs j WHERE j.submission_id = :submission AND j.script_id = :script
                 AND json_extract(j.snapshot_json, '$.policy.mode')='enforce'
                 AND (j.status != 'succeeded'
                      OR COALESCE(json_extract(j.result_json, '$.consistency.outcome'), '') != 'step_passed')
           )""", {"submission": submission_id, "script": CONSISTENCY_SCRIPT_ID},
    ).fetchone()
    if run is None or run['status'] != 'active':
        return None
    steps = json.loads(run['steps_json'])
    kind = step_kind(steps[run['step_index']]) if run['step_index'] < len(steps) else None
    return 'ai' if kind == 'score' else kind


def finish_step(connection, submission_id, kind, passed, now):
    """Return False for legacy submissions; never complete a later step early."""
    run = connection.execute('SELECT * FROM audit_runs WHERE submission_id = ?', (submission_id,)).fetchone()
    if run is None:
        return False
    if review_stage(connection, submission_id) != kind:
        return True
    row = connection.execute('''SELECT n.*, i.flow_version_id FROM node_submissions s
        JOIN node_instances n ON n.id = s.node_instance_id
        JOIN flow_instances i ON i.id = n.flow_instance_id
        WHERE s.id = ? AND s.attempt_no = n.attempt_no''', (submission_id,)).fetchone()
    if row is None or row['status'] not in {'reviewing', 'audit_error'}:
        return True
    next_index = run['step_index'] + (1 if passed else 0)
    completed = passed and next_index == len(json.loads(run['steps_json']))
    status = 'approved' if completed else 'reviewing' if passed else 'rejected'
    connection.execute('UPDATE audit_runs SET step_index = ?, status = ? WHERE submission_id = ?',
                       (next_index, 'completed' if completed else 'active' if passed else 'rejected', submission_id))
    connection.execute('UPDATE node_submissions SET status = ? WHERE id = ?', (status, submission_id))
    connection.execute('UPDATE node_instances SET status = ?, approved_at = ? WHERE id = ?',
                       (status, now if completed else None, row['id']))
    if status in {'approved', 'rejected'}:
        enqueue_review_event(connection, submission_id=str(submission_id), status=status)
    if not passed:
        connection.execute(
            """UPDATE audit_jobs SET status='cancelled', cancellation_reason='manual_rejected',
               finished_at=?, updated_at=? WHERE submission_id=? AND status='pending'
               AND (script_id != ? OR json_extract(snapshot_json, '$.policy.mode') != 'observe')""",
            (now, now, submission_id, CONSISTENCY_SCRIPT_ID),
        )
    if completed or not passed:
        from app.repositories.flow_runtime_state import advance_downstream, complete_flow_if_ready, version_config
        config = version_config(connection, row['flow_version_id'])
        advance_downstream(connection, row['flow_instance_id'], row['flow_version_id'], config)
        if completed:
            complete_flow_if_ready(connection, row['flow_instance_id'], now)
            from app.repositories.unified_task_completion import record_task_completed
            record_task_completed(connection, row['flow_instance_id'], now)
    return True


def can_amend_review(connection, submission_id, status):
    run = connection.execute('SELECT * FROM audit_runs WHERE submission_id = ?', (submission_id,)).fetchone()
    if not run or status not in {'approved', 'rejected'}:
        return False
    steps = json.loads(run['steps_json'])
    if not steps or step_kind(steps[-1]) != 'manual':
        return False
    if run['status'] == 'completed':
        return True
    if run['status'] != 'rejected' or run['step_index'] != len(steps) - 1:
        return False
    return connection.execute(
        """SELECT 1 FROM audit_manual_reviews m
           JOIN node_submissions s ON s.node_instance_id = m.node_instance_id
           WHERE s.id = ? AND json_extract(m.evidence_snapshot, '$.sources[0].submissionId') = s.id
             AND json_type(m.evidence_snapshot, '$.passed') = 'false'
           LIMIT 1""", (submission_id,),
    ).fetchone() is not None


def file_review_evidence(connection, instance_id, config, node_key):
    node = node_by_key(config, node_key)
    row = connection.execute('''SELECT s.* FROM node_instances n LEFT JOIN node_submissions s
        ON s.node_instance_id = n.id AND s.attempt_no = n.attempt_no
        WHERE n.flow_instance_id = ? AND n.node_key = ?''', (instance_id, node_key)).fetchone()
    submission_id = row['id'] if row else None
    from app.repositories.submission_files import rows as submission_file_rows

    files = [
        {key: row[key] for key in ('id', 'original_name', 'content_type', 'size_bytes', 'storage_key')}
        for row in submission_file_rows(connection, submission_id)
    ]
    # Neither AI results nor mutable node status belong in the teacher's evidence.
    source = {'nodeKey': node_key, 'title': node['title'], 'kind': node['kind'],
              'requirement': node.get('requirement', ''), 'infoFields': [], 'answerSheet': None,
              'status': 'submitted' if submission_id else 'locked', 'submissionId': submission_id,
              'submittedAt': row['submitted_at'] if submission_id else None,
              'submission': json.loads(row['payload_snapshot']) if submission_id else {},
              'files': [dict(file) for file in files]}
    run = connection.execute('SELECT step_index, steps_json, status FROM audit_runs WHERE submission_id = ?', (submission_id,)).fetchone()
    evidence = {'nodeKey': node_key, 'sources': [source]}
    review_steps = node.get('fileReviewSteps') if structured_steps(node) else legacy_manual_steps(node)
    if review_steps and run:
        evidence['reviewStepIndex'] = min(run['step_index'], len(json.loads(run['steps_json'])) - 1)
    identity = evidence
    if node.get('kind') in {'file', 'confirmation'}:
        identity = {**evidence, 'sources': [{key: value for key, value in source.items()
                                          if key not in {'title', 'requirement'}}]}
        # Preserve an in-flight draft created before mutable labels were excluded.
        version = connection.execute("""SELECT v.config_snapshot FROM flow_instances i
            JOIN flow_versions v ON v.id = i.flow_version_id WHERE i.id = ?""", (instance_id,)).fetchone()
        original = node_by_key(json.loads(version['config_snapshot']), node_key)
        legacy = {**evidence, 'sources': [{**source, 'title': original['title'],
                                         'requirement': original.get('requirement', '')}]}
        legacy_hash = hashlib.sha256(json.dumps(legacy, ensure_ascii=False, sort_keys=True,
                                                separators=(',', ':')).encode()).hexdigest()
        draft = connection.execute("""SELECT d.evidence_hash FROM audit_manual_feedback_drafts d
            JOIN node_instances n ON n.id = d.node_instance_id
            WHERE n.flow_instance_id = ? AND n.node_key = ?""", (instance_id, node_key)).fetchone()
        if draft and draft['evidence_hash'] == legacy_hash:
            return evidence, legacy_hash
    encoded = json.dumps(identity, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return evidence, hashlib.sha256(encoded.encode()).hexdigest()


def file_review_detail(connection, row, config, node, status):
    from app.repositories.manual_feedback import draft_feedback, published_feedback
    evidence, fingerprint = file_review_evidence(connection, row['flow_instance_id'], config, row['node_key'])
    submission_id = evidence['sources'][0]['submissionId']
    history = connection.execute('''SELECT m.*, a.name AS teacher_name FROM audit_manual_reviews m
        LEFT JOIN teacher_accounts a ON a.id = m.teacher_id WHERE m.flow_instance_id = ? AND m.node_key = ?
        ORDER BY m.created_at DESC, m.id DESC''', (row['flow_instance_id'], row['node_key'])).fetchall()
    reference_files = []
    for key, metadata in asset_entries(node):
        label = '填写模板' if key == 'templateAsset' else '参考示例' if node['kind'] == 'confirmation' else '填写参考'
        asset_id = metadata.get('assetId')
        if not asset_id:
            continue
        asset = connection.execute('''SELECT a.id, a.original_name, a.storage_key FROM flow_assets a
            JOIN flow_versions v ON v.flow_id = a.flow_id
            WHERE a.asset_kind = 'template' AND v.id = ? AND a.id = ? AND a.node_key = ?''',
            (row['flow_version_id'], asset_id, row['node_key'])).fetchone()
        if asset:
            reference_files.append({**dict(asset), 'label': label})
    prior_ai = []
    if submission_id:
        for task in connection.execute('''SELECT step_index, snapshot_json, result_json FROM audit_jobs
            WHERE submission_id = ? AND step_index IS NOT NULL AND status = 'succeeded'
              AND script_id != ? ORDER BY step_index''', (submission_id, CONSISTENCY_SCRIPT_ID)):
            result = json.loads(task['result_json'])
            snapshot = json.loads(task['snapshot_json'])
            prior_ai.append({'step': task['step_index'] + 1, 'scriptName': snapshot.get('scriptName', 'AI 审核'),
                             'passed': result['passed'], 'reason': result.get('reason', '')})
    from app.repositories.effective_files import effective_files
    preview_files = effective_files(connection, evidence['sources'][0]['files'])
    return {'previewFiles': preview_files, 'referenceFiles': reference_files, 'nodeInstanceId': row['id'], 'title': node['title'], 'requirement': node.get('requirement', ''),
            'student': {'name': row['name'], 'studentNo': row['student_no']}, 'status': status,
            'canAmend': can_amend_review(connection, submission_id, status),
            'canReview': status == 'reviewing' and review_stage(connection, submission_id) == 'manual',
            'evidenceHash': fingerprint, 'sources': evidence['sources'], 'sourceReviews': [], 'priorAiResults': prior_ai,
            'feedbackDraft': draft_feedback(connection, row['id'], fingerprint),
            'feedback': published_feedback(connection, row['flow_instance_id'], row['node_key'], fingerprint),
            'history': [{'id': item['id'], 'remark': item['remark'], 'reviewedAt': item['created_at'],
                         'teacherName': item['teacher_name'] or '原审核教师',
                         'passed': json.loads(item['evidence_snapshot']).get('passed')}
                        for item in history]}


def decide_file_review(connection, row, config, node, status, teacher_id, evidence_hash, remark, revision, passed, operation_id=None, *, reviewer=None):
    from app.repositories.manual_reviews import ManualReviewConflict
    from app.repositories.manual_feedback import publish_feedback
    if len(remark) > 1000:
        raise ValueError('审核评语不能超过 1000 字')
    if operation_id:
        existing = connection.execute(
            'SELECT id, evidence_hash, evidence_snapshot, remark, created_at '
            'FROM audit_manual_reviews WHERE node_instance_id = ? AND operation_id = ?',
            (row['id'], operation_id),
        ).fetchone()
        if existing is not None:
            snapshot = json.loads(existing['evidence_snapshot'])
            if (existing['evidence_hash'] != evidence_hash
                    or existing['remark'] != remark.strip()
                    or bool(snapshot.get('passed')) != bool(passed)):
                raise ManualReviewConflict('重复操作编号对应的审核内容不一致')
            source = snapshot.get('sources', [{}])[0]
            return ('approved' if snapshot.get('passed') else 'rejected', source.get('submissionId'),
                    existing['id'], existing['created_at'])
    evidence, fingerprint = file_review_evidence(connection, row['flow_instance_id'], config, row['node_key'])
    submission_id = evidence['sources'][0]['submissionId']
    amending = can_amend_review(connection, submission_id, status)
    if fingerprint != evidence_hash or (not amending and (status != 'reviewing' or review_stage(connection, submission_id) != 'manual')):
        raise ManualReviewConflict('本次材料或审核状态已变化，请刷新后重试')
    from app.repositories.memory_consistency import allow_finalization
    if not allow_finalization(connection, submission_id, amending=amending):
        connection.commit()
        raise ManualReviewConflict('记忆一致性正在重新核对，请稍后刷新')
    publish_feedback(connection, row['id'], teacher_id, fingerprint, revision, remark, reviewer)
    now = utc_now_iso()
    review_id = str(uuid.uuid4())
    connection.execute('UPDATE audit_manual_feedback_drafts SET revision = revision + 1 WHERE node_instance_id = ?', (row['id'],))
    connection.execute('''INSERT INTO audit_manual_reviews
        (id, flow_instance_id, node_instance_id, node_key, evidence_hash, evidence_snapshot, teacher_id, remark, operation_id, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
        (review_id, row['flow_instance_id'], row['id'], row['node_key'], fingerprint,
         json.dumps({**evidence, 'passed': passed}, ensure_ascii=False), teacher_id, remark.strip(), operation_id, now))
    if amending:
        if status == 'approved' and not passed:
            from app.domain.workflow_revision import reachable_successors
            from app.repositories.manual_review_state import invalidate_nodes
            affected = reachable_successors(config, {row['node_key']})
            invalidate_nodes(connection, row['flow_instance_id'], config, affected, now)
        run = connection.execute('SELECT steps_json FROM audit_runs WHERE submission_id = ?', (submission_id,)).fetchone()
        connection.execute("UPDATE audit_runs SET status = 'active', step_index = ? WHERE submission_id = ?", (len(json.loads(run['steps_json'])) - 1, submission_id))
        connection.execute("UPDATE node_instances SET status = 'reviewing', approved_at = NULL WHERE id = ?", (row['id'],))
    finish_step(connection, submission_id, 'manual', passed, now)
    decision = connection.execute('SELECT status FROM node_instances WHERE id = ?', (row['id'],)).fetchone()['status']
    return decision, submission_id, review_id, now
