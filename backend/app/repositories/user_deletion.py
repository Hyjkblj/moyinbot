"""Explicit account ownership graph and transactional online-data removal."""
import hashlib
import json
import uuid

from fastapi import HTTPException

from app.core.database import get_connection
from app.services.security import utc_now_iso

# Order is child-first, including the RESTRICT references between assets/versions.
ORDER = ['audit_manual_feedback_context', 'audit_manual_feedback_drafts', 'audit_manual_feedback', 'audit_manual_feedback_files', 'audit_manual_reviews',
         'audit_jobs', 'audit_runs',
         'memory_flow_event_outbox', 'memory_fill_apply_jobs', 'memory_fill_operations',
         'memory_prefill_jobs', 'task_file_snapshots', 'receiver_uploaded_files', 'receiver_template_download_events',
         'student_uploaded_files', 'node_template_download_events', 'node_submissions', 'node_drafts',
         'node_deadline_overrides', 'flow_preview_sessions', 'node_instances', 'flow_instances',
         'flow_versions',
         'flow_assets', 'flow_roster_entries', 'flows',
         'flow_groups',
         'teacher_drive_files', 'audit_model_cards', 'teacher_invitations',
         'sms_challenges', 'password_recoveries', 'audit_logs', 'student_sessions',
         'teacher_sessions', 'student_accounts', 'teacher_accounts']


def scope(db, kind, account_id):
    account = db.execute(f'SELECT * FROM {kind}_accounts WHERE id = ?', (account_id,)).fetchone()
    if account is None:
        raise HTTPException(404, detail='用户不存在')
    from app.repositories.administrator_roles import is_administrator
    if is_administrator(kind, account, db) or (kind == 'student' and account['account_kind'] != 'normal'):
        raise HTTPException(409, detail='系统账号受到保护')
    data = {}

    def select(table, condition, args=()):
        rows = db.execute(f'SELECT rowid AS _rowid, * FROM {table} WHERE {condition}', args).fetchall()
        data.setdefault(table, {}).update({r['_rowid']: dict(r) for r in rows})

    def children(table, column, parent, parent_key='id'):
        values = [r[parent_key] for r in data.get(parent, {}).values()]
        for offset in range(0, len(values), 400):
            batch = values[offset:offset + 400]
            select(table, f'{column} IN ({",".join("?" for _ in batch)})', batch)

    select(f'{kind}_accounts', 'id = ?', (account_id,))
    if kind == 'teacher':
        select('teacher_drive_files', 'owner_teacher_id = ?', (account_id,))
        select('flows', 'owner_id = ?', (str(account_id),))
        select('flow_groups', 'owner_teacher_id = ?', (account_id,))
        select('student_accounts', 'preview_owner_teacher_id = ?', (account_id,))
        select('audit_model_cards', 'owner_teacher_id = ?', (account_id,))
        select('teacher_invitations', 'created_by = ? OR used_by_teacher_id = ? OR employee_no = ?', (account_id, account_id, account['employee_no']))
    else:
        select('flow_roster_entries', 'student_no = ?', (account['student_no'],))
    unified_user = account['user_id'] if 'user_id' in account.keys() else None
    unified_generation = account['user_generation'] if unified_user else None
    if unified_generation:
        select('teacher_invitations', 'created_by=?', (f'user:{unified_user}:{unified_generation}',))
    unified_schema = unified_generation and any(
        row['name'] == 'publisher_user_id' for row in db.execute('PRAGMA table_info(flows)')
    )
    file_operations = db.execute(
        "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='user_file_operations'"
    ).fetchone()
    if file_operations:
        if kind == 'teacher':
            select('user_file_operations', 'teacher_id=? AND teacher_created_at=?', (account_id, account['created_at']))
        if unified_generation:
            select('teacher_drive_files', 'owner_user_id=? AND owner_user_generation=?',
                   (unified_user, unified_generation))
            select('user_file_operations', 'actor_id=? AND actor_generation=?', (unified_user, unified_generation))
            select('receiver_uploaded_files', 'receiver_user_id=? AND receiver_user_generation=?',
                   (unified_user, unified_generation))
            select('receiver_template_download_events', 'receiver_user_id=? AND receiver_user_generation=?',
                   (unified_user, unified_generation))
    if unified_schema:
        select('flows', "authoring_mode='simple' AND publisher_user_id=? AND publisher_user_generation=?",
               (unified_user, unified_generation))
        if kind == 'student':
            select('flows', "authoring_mode='legacy' AND owner_id=?", (unified_user,))
        if any(row['name'] == 'owner_user_id' for row in db.execute('PRAGMA table_info(flow_groups)')):
            select('flow_groups', 'owner_user_id=?', (unified_user,))
        select('flow_roster_entries', "binding_state='bound' AND receiver_user_id=? AND receiver_user_generation=?",
               (unified_user, unified_generation))
        children('flow_instances', 'assignment_id', 'flow_roster_entries')
    children('flow_versions', 'flow_id', 'flows')
    children('flow_instances', 'flow_version_id', 'flow_versions')
    children('flow_instances', 'student_account_id', 'student_accounts')
    children('flow_preview_sessions', 'flow_instance_id', 'flow_instances')
    children('node_instances', 'flow_instance_id', 'flow_instances')
    children('node_submissions', 'node_instance_id', 'node_instances')
    if file_operations:
        for table in ['task_file_snapshots', 'user_file_operations']:
            children(table, 'flow_id', 'flows')
            children(table, 'node_instance_id', 'node_instances')
    for table in ['audit_manual_reviews', 'audit_manual_feedback_files', 'audit_manual_feedback', 'node_deadline_overrides']:
        children(table, 'flow_instance_id', 'flow_instances')
    for table in ['audit_manual_feedback_drafts', 'node_drafts', 'student_uploaded_files',
                  'receiver_uploaded_files', 'node_template_download_events',
                  'memory_flow_event_outbox', 'memory_fill_apply_jobs', 'memory_fill_operations',
                  'memory_prefill_jobs',
                  'receiver_template_download_events', 'audit_jobs']:
        children(table, 'node_instance_id', 'node_instances')
    for table in ['audit_runs', 'audit_manual_feedback_context']:
        children(table, 'submission_id', 'node_submissions')
    for table in ['flow_assets', 'flow_roster_entries']:
        children(table, 'flow_id', 'flows')
    for role in ['student', 'teacher']:
        children(f'{role}_sessions', f'{role}_account_id', f'{role}_accounts')
        for row in data.get(f'{role}_accounts', {}).values():
            for table in ['sms_challenges', 'password_recoveries']:
                select(table, 'role = ? AND (account_id = ? OR phone = ?)', (role, row['id'], row.get('phone')))
    # Audit row identifiers are scoped by entity type; UUID-based flow records are globally unique.
    for table, rows in list(data.items()):
        primary_keys = [r['name'] for r in db.execute(f'PRAGMA table_info({table})') if r['pk']]
        for row in rows.values():
            key = json.dumps({column: row[column] for column in primary_keys}, ensure_ascii=False, sort_keys=True)
            select('audit_logs', 'entity_type = ? AND entity_id = ?', ('database:' + table, key))
            legacy_tables = {
                'audit_runs': ('file_review_runs',),
                'audit_jobs': ('file_review_ai_tasks',),
                'audit_manual_feedback_context': ('file_review_feedback_context', 'audit_feedback_context'),
                'audit_manual_reviews': ('manual_reviews',),
                'audit_manual_feedback': ('manual_feedback',),
                'audit_manual_feedback_drafts': ('manual_feedback_drafts',),
                'audit_manual_feedback_files': ('manual_feedback_files',),
            }.get(table, ())
            for legacy_table in legacy_tables:
                select('audit_logs', 'entity_type = ? AND entity_id = ?', ('database:' + legacy_table, key))
            if table == 'node_submissions':
                select('audit_logs', 'entity_type = ? AND entity_id = ?', ('database:submissions', key))
            if table == 'student_uploaded_files':
                select('audit_logs', 'entity_type = ? AND entity_id = ?', ('database:uploaded_files', key))
            if table == 'teacher_drive_files':
                select('audit_logs', 'entity_type = ? AND entity_id = ?', ('database:personal_drive_files', key))
            if table == 'node_template_download_events':
                select('audit_logs', 'entity_type = ? AND entity_id = ?', ('database:template_download_events', key))
            if table == 'node_deadline_overrides':
                select('audit_logs', 'entity_type = ? AND entity_id = ?', ('database:student_deadline_overrides', key))
            if table == 'flow_groups':
                select('audit_logs', 'entity_type = ? AND entity_id = ?', ('database:workflow_groups', key))
            if table == 'flow_roster_entries':
                select('audit_logs', "entity_type = 'flow_roster' AND entity_id = ?", (f"{row['flow_id']}:{row['id']}",))
            if table in ('student_accounts', 'teacher_accounts'):
                select('audit_logs', 'entity_type = ? AND entity_id = ?', (table.removesuffix('s'), str(row['id'])))
            value = row.get('id')
            if value is not None:
                if isinstance(value, str) and len(value) >= 32:
                    select('audit_logs', 'entity_id = ? OR substr(entity_id, 1, ?) = ?', (value, len(value) + 1, value + ':'))
                else:
                    select('audit_logs', 'entity_type = ? AND entity_id = ?', (table, str(value)))
    if kind == 'teacher':
        select('audit_logs', 'actor_id = ?', (str(account_id),))
    if unified_schema:
        select('audit_logs', "entity_type IN ('unified_task_event','user_operation') AND actor_id=?", (unified_user,))
        select('audit_logs', """entity_type='unified_task_event' AND
               json_extract(CASE WHEN json_valid(after_data) THEN after_data END,'$.subjectUserId')=?""", (unified_user,))
        task_ids = [row['id'] for row in data.get('flows', {}).values() if row.get('authoring_mode') == 'simple']
        for offset in range(0, len(task_ids), 400):
            batch = task_ids[offset:offset + 400]
            select('audit_logs', f"""entity_type IN ('unified_task_event','user_operation') AND
                   json_extract(CASE WHEN json_valid(after_data) THEN after_data END,'$.taskId')
                   IN ({','.join('?' for _ in batch)})""", batch)
    # Historic rows may no longer exist, so also match identities inside snapshots.
    number_keys = ('student_no', 'studentNo') if kind == 'student' else ('employee_no', 'employeeNo')
    number = account[number_keys[0]]

    def contains_identity(value):
        if isinstance(value, dict):
            if any(value.get(k) == number for k in number_keys):
                return True
            return any(contains_identity(v) for v in value.values())
        return isinstance(value, list) and any(contains_identity(v) for v in value)

    for log in db.execute('SELECT rowid AS _rowid, * FROM audit_logs'):
        for column in ('before_data', 'after_data'):
            try:
                snapshot = json.loads(log[column] or 'null')
            except (ValueError, TypeError):
                continue
            if contains_identity(snapshot):
                data.setdefault('audit_logs', {})[log['_rowid']] = dict(log)
                break
    return dict(account), data


def summarize(account, data, kind):
    digest = hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    keys = sorted({r['storage_key'] for table, rows in data.items() if table != 'user_file_operations'
                   for r in rows.values() if r.get('storage_key')})
    keys = sorted(set(keys) | {document['storageKey'] for row in data.get('flows', {}).values()
                              for document in json.loads(row.get('source_documents_json') or '[]')})
    instances = data.get('flow_instances', {}).values()
    return {'account': account['student_no' if kind == 'student' else 'employee_no'], 'name': account['name'],
            'digest': digest, 'counts': {k: len(v) for k, v in data.items() if v}, 'files': len(keys),
            'affectedStudents': len({r['student_account_id'] for r in instances if r['student_account_id'] is not None}),
            'affectedTaskUsers': len({r.get('receiver_user_id') for r in data.get('flow_roster_entries', {}).values()
                                      if r.get('receiver_user_id')}),
            'keys': keys}


def _combined_digest(sql_digest, json_digest):
    return hashlib.sha256((sql_digest + ":" + json_digest).encode()).hexdigest()


def _management_target(db, kind, account_id, user_id, generation, management_record):
    if management_record is not None:
        from app.services.user_identity import recheck_user_session, require_management_capability
        require_management_capability(recheck_user_session(db, management_record), "account.manage")
    if user_id is not None or generation is not None or management_record is not None:
        from app.repositories.administrator_roles import target_account
        if user_id is None and generation is None:
            account = db.execute(f'SELECT user_id,user_generation FROM {kind}_accounts WHERE id=?', (account_id,)).fetchone()
            if account is None:
                raise HTTPException(404, '用户不存在')
            user_id, generation = account['user_id'], account['user_generation']
        if not user_id or not generation:
            raise HTTPException(409, '目标用户缺少规范身份映射')
        target_kind, row = target_account(db, user_id, generation)
        if (target_kind, row["id"]) != (kind, account_id):
            raise HTTPException(409, "目标账号已变化")


def preview(kind, account_id, *, user_id=None, user_generation=None, management_record=None):
    from app.core.extension_migration import deletion_summary
    with get_connection() as db:
        db.execute('BEGIN')
        _management_target(db, kind, account_id, user_id, user_generation, management_record)
        account, data = scope(db, kind, account_id)
        result = summarize(account, data, kind)
    extension = deletion_summary(kind, account_id)
    result['digest'] = _combined_digest(result['digest'], extension['digest'])
    result['extensionCounts'] = extension['counts']
    result.pop('keys')
    return result


def start(kind, account_id, confirmation, digest, remove_allowlist, *, user_id=None, user_generation=None, management_record=None):
    from app.core.extension_migration import deletion_summary, freeze_subject, purge_subject
    from app.core.extension_state import checkpoint_state
    with get_connection() as db:
        db.execute('BEGIN')
        _management_target(db, kind, account_id, user_id, user_generation, management_record)
        account, data = scope(db, kind, account_id)
        summary = summarize(account, data, kind)
        target_pair = (account['user_id'], account['user_generation'])
        from app.core.extension_state import subject_key
        expected_subject = subject_key(kind, account_id, db, allow_frozen=True, allow_inactive=True)
    extension = deletion_summary(kind, account_id)
    if confirmation != summary['account'] or digest != _combined_digest(summary['digest'], extension['digest']):
        raise HTTPException(409, detail='确认账号不匹配或关联数据已变化，请重新预览')
    spec = {'sqlDigest': summary['digest'], 'removeAllowlist': bool(remove_allowlist), 'jobId': str(uuid.uuid4())}
    spec.update(userId=target_pair[0], userGeneration=target_pair[1])
    if management_record is not None:
        spec['auditActor'] = f"user:{management_record['userId']}:{management_record['userGeneration']}"
    from app.core.extension_state import StateConflict
    try:
        subject = freeze_subject(kind, account_id, spec, expected_subject=expected_subject,
                                 user_id=target_pair[0], user_generation=target_pair[1],
                                 management_record=management_record)
    except (StateConflict, ValueError) as exc:
        raise HTTPException(409, detail='管理权限或目标用户已变化，请重新预览') from exc
    result = delete_frozen_sql(subject, spec, management_record=management_record)
    purge_subject(subject)
    checkpoint_state(compact_deleted=True)
    return result


def delete_frozen_sql(subject, spec, *, management_record=None):
    from app.core.extension_state import subject_identity, subject_key
    kind, account_id = subject_identity(subject)
    with get_connection() as db:
        db.execute('BEGIN IMMEDIATE')
        if management_record is not None:
            from app.repositories.administrator_roles import management_actor
            management_actor(db, management_record)
        existing = db.execute(f'SELECT id FROM {kind}_accounts WHERE id=?', (account_id,)).fetchone()
        if existing is None:
            return {'id': spec['jobId'], 'status': 'pending'}
        if subject_key(kind, account_id, db, allow_frozen=True, allow_inactive=True) != subject:
            raise HTTPException(409, detail='原账号代次已改变，拒绝删除新账号')
        account, data = scope(db, kind, account_id)
        if 'userId' in spec and (account['user_id'], account['user_generation']) != (spec['userId'], spec['userGeneration']):
            raise HTTPException(409, detail='目标用户代次已变化，拒绝删除')
        summary = summarize(account, data, kind)
        if summary['digest'] != spec['sqlDigest']:
            raise HTTPException(409, detail='关联数据已变化，账号已冻结，请重新预览后确认删除')
        if kind == 'teacher':
            db.execute('UPDATE audit_script_runtime_states SET updated_by=NULL WHERE updated_by=?', (account_id,))
        # In-flight writers may still be in OSS. Let the file worker clean their
        # exact keys after the lease ends, and prevent final SQL registration.
        for row_id in data.get('user_file_operations', {}):
            db.execute(
                "DELETE FROM user_file_operations WHERE rowid=? AND status IN ('ready','failed')", (row_id,),
            )
            db.execute(
                """UPDATE user_file_operations SET status='discarding',purge_on_finish=1,
                   actor_json='{}',command_json='{}' WHERE rowid=?""", (row_id,),
            )
        for table in ORDER:
            rows = data.get(table, {})
            if rows:
                db.executemany(f'DELETE FROM {table} WHERE rowid=?', [(i,) for i in rows])
        if spec['removeAllowlist'] and kind == 'student':
            db.execute('DELETE FROM registration_allowlist WHERE student_no=?', (summary['account'],))
        db.execute('INSERT INTO user_deletion_jobs(id,status,keys_json,created_at) VALUES (?,?,?,?)',
            (spec['jobId'], 'pending', json.dumps(summary['keys']), utc_now_iso()))
        if spec.get('auditActor'):
            db.execute("INSERT INTO audit_logs(actor_id,action,entity_type,entity_id,after_data,created_at) "
                       "VALUES (?,'user_deleted','user',?,?,?)", (spec['auditActor'], spec.get('userId'),
                       json.dumps({'userId': spec.get('userId'), 'userGeneration': spec.get('userGeneration'),
                                   'jobId': spec['jobId']}), utc_now_iso()))
    return {'id': spec['jobId'], 'status': 'pending'}
