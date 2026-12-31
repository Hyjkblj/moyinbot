import json
import re
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from app.core.audit_migration import (
    AUDIT_JOBS_SCHEMA,
    migrate_audit_jobs,
    remove_manual_node_rejections,
    remove_manual_source_reviews,
    rename_audit_tables,
    rename_manual_audit_tables,
)
from app.core.config import settings

SCHEMA = """
CREATE TABLE IF NOT EXISTS node_redo_dependencies (
    flow_instance_id TEXT NOT NULL REFERENCES flow_instances(id) ON DELETE CASCADE,
    source_node_key TEXT NOT NULL,
    target_node_key TEXT NOT NULL,
    PRIMARY KEY (flow_instance_id, source_node_key, target_node_key)
);

CREATE TABLE IF NOT EXISTS material_export_jobs (
    id TEXT PRIMARY KEY,
    teacher_id INTEGER NOT NULL REFERENCES teacher_accounts(id) ON DELETE CASCADE,
    version_id TEXT NOT NULL REFERENCES flow_versions(id) ON DELETE CASCADE,
    flow_name TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('pending', 'running', 'completed', 'failed', 'expired')),
    filename TEXT,
    error TEXT,
    created_at TEXT NOT NULL,
    finished_at TEXT,
    expires_at TEXT,
    seen_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS active_material_export_job
    ON material_export_jobs(teacher_id, version_id) WHERE status IN ('pending', 'running');

CREATE TABLE IF NOT EXISTS teacher_review_remarks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    teacher_id INTEGER NOT NULL REFERENCES teacher_accounts(id) ON DELETE CASCADE,
    default_index INTEGER,
    content TEXT NOT NULL,
    UNIQUE (teacher_id, default_index)
);

CREATE TABLE IF NOT EXISTS user_deletion_jobs (
    id TEXT PRIMARY KEY,
    status TEXT NOT NULL CHECK(status IN ('pending', 'running', 'failed', 'completed')),
    keys_json TEXT NOT NULL,
    error TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS registration_allowlist (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    class_name TEXT NOT NULL DEFAULT '',
    student_no TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS schema_migrations (
    id TEXT PRIMARY KEY,
    applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS student_accounts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    student_no TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    must_change_password INTEGER NOT NULL DEFAULT 0
        CHECK (must_change_password IN (0, 1)),
    status TEXT NOT NULL DEFAULT 'active',
    account_kind TEXT NOT NULL DEFAULT 'normal'
        CHECK (account_kind IN ('normal', 'preview')),
    preview_owner_teacher_id INTEGER REFERENCES teacher_accounts(id),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS student_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    student_account_id INTEGER NOT NULL REFERENCES student_accounts(id) ON DELETE CASCADE,
    token_hash TEXT NOT NULL UNIQUE,
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS teacher_accounts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    employee_no TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    role TEXT NOT NULL DEFAULT 'teacher' CHECK (role IN ('teacher', 'super_admin')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS teacher_drive_files (
    id TEXT PRIMARY KEY,
    owner_teacher_id INTEGER NOT NULL REFERENCES teacher_accounts(id),
    original_name TEXT NOT NULL,
    content_type TEXT NOT NULL,
    size_bytes INTEGER NOT NULL CHECK (size_bytes >= 0),
    storage_key TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_personal_drive_owner
    ON teacher_drive_files(owner_teacher_id, created_at);

CREATE TABLE IF NOT EXISTS teacher_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    teacher_account_id INTEGER NOT NULL REFERENCES teacher_accounts(id) ON DELETE CASCADE,
    token_hash TEXT NOT NULL UNIQUE,
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    auth_method TEXT NOT NULL DEFAULT 'legacy_unknown'
        CHECK (auth_method IN ('legacy_unknown', 'password', 'bot_sso'))
);

CREATE TABLE IF NOT EXISTS teacher_invitations (
    id TEXT PRIMARY KEY,
    employee_no TEXT NOT NULL
        CHECK (length(employee_no) = 5 AND employee_no NOT GLOB '*[^0-9]*'),
    name TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'used', 'expired', 'revoked')),
    expires_at TEXT NOT NULL,
    created_by INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    used_by_teacher_id INTEGER REFERENCES teacher_accounts(id) ON DELETE SET NULL,
    used_at TEXT,
    revoked_at TEXT
    ,user_id TEXT
    ,user_generation TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_teacher_invitations_active_employee
ON teacher_invitations(employee_no)
WHERE status = 'active';

CREATE TABLE IF NOT EXISTS audit_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    actor_id TEXT,
    action TEXT NOT NULL,
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    before_data TEXT,
    after_data TEXT,
    reason TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS flow_groups (
    id TEXT PRIMARY KEY,
    owner_teacher_id INTEGER NOT NULL REFERENCES teacher_accounts(id) ON DELETE CASCADE,
    name TEXT NOT NULL CHECK(length(name) BETWEEN 1 AND 60),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(owner_teacher_id, name)
);
CREATE INDEX IF NOT EXISTS idx_workflow_groups_owner_created
    ON flow_groups(owner_teacher_id, created_at, id);

CREATE TABLE IF NOT EXISTS flows (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    owner_id TEXT NOT NULL DEFAULT 'teacher-local',
    status TEXT NOT NULL DEFAULT 'draft',
    draft_config TEXT NOT NULL DEFAULT '{"nodes":[],"edges":[]}',
    source_documents_json TEXT NOT NULL DEFAULT '[]',
    authoring_meta_json TEXT NOT NULL DEFAULT '{}',
    authoring_status TEXT NOT NULL DEFAULT 'NONE',
    authoring_version INTEGER NOT NULL DEFAULT 0,
    authoring_request_key TEXT,
    authoring_request_hash TEXT,
    authoring_approved_hash TEXT,
    authoring_reviewed_by INTEGER REFERENCES teacher_accounts(id) ON DELETE SET NULL,
    authoring_reviewed_at TEXT,
    authoring_published_version_id TEXT,
    group_id TEXT REFERENCES flow_groups(id) ON DELETE RESTRICT,
    kind TEXT NOT NULL DEFAULT 'normal' CHECK (kind IN ('normal', 'template')),
    is_shared INTEGER NOT NULL DEFAULT 0 CHECK (is_shared IN (0, 1) AND (kind = 'template' OR is_shared = 0)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS flow_roster_entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    flow_id TEXT NOT NULL REFERENCES flows(id) ON DELETE CASCADE,
    student_no TEXT NOT NULL,
    name TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'revoked')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL,
    UNIQUE(flow_id, student_no)
);

CREATE TABLE IF NOT EXISTS flow_versions (
    id TEXT PRIMARY KEY,
    flow_id TEXT NOT NULL REFERENCES flows(id) ON DELETE CASCADE,
    version_no INTEGER NOT NULL,
    config_snapshot TEXT NOT NULL,
    config_hash TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'published',
    published_by TEXT NOT NULL,
    published_at TEXT NOT NULL,
    UNIQUE(flow_id, version_no)
);

CREATE TABLE IF NOT EXISTS flow_assets (
    id TEXT PRIMARY KEY,
    asset_kind TEXT NOT NULL CHECK (asset_kind IN ('template', 'content', 'announcement')),
    flow_id TEXT NOT NULL REFERENCES flows(id) ON DELETE CASCADE,
    node_key TEXT NOT NULL,
    storage_key TEXT NOT NULL UNIQUE,
    original_name TEXT NOT NULL,
    content_type TEXT NOT NULL,
    size_bytes INTEGER NOT NULL CHECK (size_bytes >= 0),
    sha256 TEXT NOT NULL,
    etag TEXT NOT NULL,
    created_by INTEGER NOT NULL REFERENCES teacher_accounts(id),
    created_at TEXT NOT NULL,
    UNIQUE(id, asset_kind),
    CHECK (asset_kind != 'content' OR (
        content_type IN ('image/png', 'image/jpeg', 'image/webp')
        AND size_bytes BETWEEN 1 AND 5242880
    )),
    CHECK (asset_kind != 'announcement' OR (
        content_type IN ('application/pdf',
            'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
            'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
            'application/vnd.openxmlformats-officedocument.presentationml.presentation')
        AND size_bytes BETWEEN 1 AND 52428800
    ))
);
CREATE INDEX IF NOT EXISTS idx_flow_assets_node
    ON flow_assets(flow_id, node_key, asset_kind);

CREATE TABLE IF NOT EXISTS flow_instances (
    id TEXT PRIMARY KEY,
    flow_version_id TEXT NOT NULL REFERENCES flow_versions(id),
    student_account_id INTEGER NOT NULL REFERENCES student_accounts(id),
    status TEXT NOT NULL DEFAULT 'in_progress',
    started_at TEXT NOT NULL,
    completed_at TEXT,
    last_active_at TEXT NOT NULL,
    UNIQUE(flow_version_id, student_account_id)
);

CREATE TABLE IF NOT EXISTS flow_preview_sessions (
    id TEXT PRIMARY KEY,
    teacher_account_id INTEGER NOT NULL UNIQUE REFERENCES teacher_accounts(id),
    preview_owner_user_id TEXT,
    preview_owner_user_generation TEXT,
    preview_student_account_id INTEGER NOT NULL REFERENCES student_accounts(id),
    flow_id TEXT NOT NULL REFERENCES flows(id),
    flow_version_id TEXT NOT NULL UNIQUE REFERENCES flow_versions(id),
    flow_instance_id TEXT NOT NULL UNIQUE REFERENCES flow_instances(id),
    token_hash TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL CHECK (status IN ('active', 'cleaning')),
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS node_instances (
    id TEXT PRIMARY KEY,
    flow_instance_id TEXT NOT NULL REFERENCES flow_instances(id) ON DELETE CASCADE,
    node_key TEXT NOT NULL,
    status TEXT NOT NULL,
    opened_at TEXT,
    submitted_at TEXT,
    approved_at TEXT,
    or_winner_node_key TEXT,
    attempt_no INTEGER NOT NULL DEFAULT 0,
    attempt_reset_no INTEGER NOT NULL DEFAULT 0,
    UNIQUE(flow_instance_id, node_key)
);

CREATE TABLE IF NOT EXISTS audit_manual_reviews (
    id TEXT PRIMARY KEY,
    flow_instance_id TEXT NOT NULL REFERENCES flow_instances(id) ON DELETE CASCADE,
    node_instance_id TEXT NOT NULL,
    node_key TEXT NOT NULL,
    evidence_hash TEXT NOT NULL,
    evidence_snapshot TEXT NOT NULL,
    teacher_id INTEGER NOT NULL,
    remark TEXT NOT NULL DEFAULT '',
    operation_id TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_manual_reviews_node ON audit_manual_reviews(node_instance_id, created_at);

CREATE TABLE IF NOT EXISTS audit_manual_feedback_files (
    id TEXT PRIMARY KEY,
    flow_instance_id TEXT NOT NULL REFERENCES flow_instances(id) ON DELETE CASCADE,
    node_instance_id TEXT NOT NULL,
    evidence_hash TEXT NOT NULL,
    source_file_id TEXT NOT NULL,
    source_name TEXT NOT NULL,
    original_name TEXT NOT NULL,
    storage_key TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_manual_feedback_drafts (
    node_instance_id TEXT PRIMARY KEY REFERENCES node_instances(id) ON DELETE CASCADE,
    evidence_hash TEXT NOT NULL,
    revision INTEGER NOT NULL,
    files_json TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS audit_manual_feedback (
    id TEXT PRIMARY KEY,
    flow_instance_id TEXT NOT NULL REFERENCES flow_instances(id) ON DELETE CASCADE,
    node_instance_id TEXT NOT NULL,
    node_key TEXT NOT NULL,
    evidence_hash TEXT NOT NULL,
    revision INTEGER NOT NULL,
    files_json TEXT NOT NULL,
    remark TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(node_instance_id, revision)
);
CREATE INDEX IF NOT EXISTS idx_audit_manual_feedback_node ON audit_manual_feedback(flow_instance_id, node_key);
CREATE TABLE IF NOT EXISTS audit_manual_feedback_context (
    feedback_id TEXT PRIMARY KEY REFERENCES audit_manual_feedback(id) ON DELETE CASCADE,
    submission_id TEXT NOT NULL REFERENCES node_submissions(id) ON DELETE CASCADE,
    step_index INTEGER NOT NULL
);


CREATE TABLE IF NOT EXISTS node_drafts (
    node_instance_id TEXT PRIMARY KEY REFERENCES node_instances(id) ON DELETE CASCADE,
    payload TEXT NOT NULL,
    memory_fill_json TEXT NOT NULL DEFAULT '{}',
    revision INTEGER NOT NULL DEFAULT 0 CHECK(revision >= 0),
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS memory_prefill_jobs (
    id TEXT PRIMARY KEY,
    node_instance_id TEXT NOT NULL REFERENCES node_instances(id) ON DELETE CASCADE,
    student_account_id INTEGER REFERENCES student_accounts(id) ON DELETE CASCADE,
    user_id TEXT,
    user_generation TEXT,
    assignment_revision INTEGER,
    attempt_no INTEGER NOT NULL CHECK(attempt_no >= 0),
    status TEXT NOT NULL CHECK(status IN ('queued', 'running', 'completed', 'failed')),
    attempts INTEGER NOT NULL DEFAULT 0 CHECK(attempts >= 0),
    lease_token TEXT,
    lease_until TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(node_instance_id, student_account_id, attempt_no),
    CHECK ((user_id IS NULL) = (user_generation IS NULL)),
    CHECK (student_account_id IS NOT NULL OR user_id IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS idx_memory_prefill_queue
    ON memory_prefill_jobs(status, lease_until, created_at);

CREATE TABLE IF NOT EXISTS memory_fill_operations (
    id TEXT PRIMARY KEY,
    operation_id TEXT NOT NULL,
    node_instance_id TEXT NOT NULL REFERENCES node_instances(id) ON DELETE CASCADE,
    student_account_id INTEGER REFERENCES student_accounts(id) ON DELETE CASCADE,
    user_id TEXT,
    user_generation TEXT,
    assignment_revision INTEGER,
    operation_kind TEXT NOT NULL CHECK(operation_kind IN ('form', 'workbook')),
    status TEXT NOT NULL CHECK(status IN ('queued', 'running', 'ready', 'applied', 'failed', 'cancelled', 'expired')),
    request_json TEXT NOT NULL,
    scope_json TEXT NOT NULL,
    preview_json TEXT,
    receipt_json TEXT,
    lease_token TEXT,
    lease_until TEXT,
    attempts INTEGER NOT NULL DEFAULT 0 CHECK(attempts >= 0),
    error_code TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    UNIQUE(node_instance_id, student_account_id, operation_id),
    CHECK ((user_id IS NULL) = (user_generation IS NULL)),
    CHECK (student_account_id IS NOT NULL OR user_id IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS idx_memory_fill_queue ON memory_fill_operations(status, lease_until, created_at);

CREATE TABLE IF NOT EXISTS memory_fill_apply_jobs (
    id TEXT PRIMARY KEY,
    node_instance_id TEXT NOT NULL REFERENCES node_instances(id) ON DELETE CASCADE,
    student_account_id INTEGER REFERENCES student_accounts(id) ON DELETE CASCADE,
    user_id TEXT,
    user_generation TEXT,
    assignment_revision INTEGER,
    operation_id TEXT NOT NULL,
    request_json TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('queued', 'running', 'completed', 'failed')),
    attempts INTEGER NOT NULL DEFAULT 0 CHECK(attempts >= 0),
    lease_token TEXT,
    lease_until TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(node_instance_id, student_account_id, operation_id),
    CHECK ((user_id IS NULL) = (user_generation IS NULL)),
    CHECK (student_account_id IS NOT NULL OR user_id IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS idx_memory_fill_apply_queue
    ON memory_fill_apply_jobs(status, lease_until, created_at);

CREATE TABLE IF NOT EXISTS memory_flow_event_outbox (
    id TEXT PRIMARY KEY,
    event_id TEXT NOT NULL UNIQUE,
    student_account_id INTEGER REFERENCES student_accounts(id) ON DELETE CASCADE,
    user_id TEXT,
    user_generation TEXT,
    assignment_revision INTEGER,
    flow_instance_id TEXT NOT NULL REFERENCES flow_instances(id) ON DELETE CASCADE,
    node_instance_id TEXT NOT NULL REFERENCES node_instances(id) ON DELETE CASCADE,
    event_type TEXT NOT NULL CHECK(event_type IN (
        'memory.prefill_applied', 'memory.prefill_replaced', 'memory.reference_accepted'
    )),
    occurred_at TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending', 'delivered')),
    attempts INTEGER NOT NULL DEFAULT 0 CHECK(attempts >= 0),
    created_at TEXT NOT NULL,
    delivered_at TEXT,
    CHECK ((user_id IS NULL) = (user_generation IS NULL)),
    CHECK (student_account_id IS NOT NULL OR user_id IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS idx_memory_flow_event_outbox_delivery
    ON memory_flow_event_outbox(status, created_at, id);

CREATE TABLE IF NOT EXISTS node_submissions (
    id TEXT PRIMARY KEY,
    node_instance_id TEXT NOT NULL REFERENCES node_instances(id) ON DELETE CASCADE,
    attempt_no INTEGER NOT NULL,
    idempotency_key TEXT NOT NULL,
    payload_snapshot TEXT NOT NULL,
    memory_fill_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL,
    submitted_at TEXT NOT NULL,
    UNIQUE(node_instance_id, attempt_no),
    UNIQUE(node_instance_id, idempotency_key)
);

CREATE TABLE IF NOT EXISTS student_memory_graph_revisions (
    student_account_id INTEGER PRIMARY KEY REFERENCES student_accounts(id) ON DELETE CASCADE,
    graph_revision INTEGER NOT NULL DEFAULT 0 CHECK(graph_revision >= 0),
    privacy_fence_revision INTEGER NOT NULL DEFAULT 0 CHECK(privacy_fence_revision >= 0)
);
CREATE TABLE IF NOT EXISTS student_memory_graph_dirty (
    student_account_id INTEGER PRIMARY KEY REFERENCES student_accounts(id) ON DELETE CASCADE,
    graph_revision INTEGER NOT NULL DEFAULT 0 CHECK(graph_revision >= 0),
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TRIGGER IF NOT EXISTS memory_graph_student_account_update
AFTER UPDATE OF status,account_kind,created_at,name,student_no ON student_accounts
WHEN OLD.status IS NOT NEW.status OR OLD.account_kind IS NOT NEW.account_kind
  OR OLD.created_at IS NOT NEW.created_at OR OLD.name IS NOT NEW.name
  OR OLD.student_no IS NOT NEW.student_no
BEGIN
    INSERT OR IGNORE INTO student_memory_graph_revisions(student_account_id) VALUES(NEW.id);
    UPDATE student_memory_graph_revisions
    SET graph_revision=graph_revision+1, privacy_fence_revision=privacy_fence_revision+1
    WHERE student_account_id=NEW.id;
END;

CREATE TRIGGER IF NOT EXISTS memory_graph_revision_insert_dirty
AFTER INSERT ON student_memory_graph_revisions
BEGIN
    INSERT INTO student_memory_graph_dirty(student_account_id,graph_revision,updated_at)
    VALUES(NEW.student_account_id,NEW.graph_revision,CURRENT_TIMESTAMP)
    ON CONFLICT(student_account_id) DO UPDATE SET
        graph_revision=excluded.graph_revision, updated_at=excluded.updated_at;
    UPDATE student_memory_graph_revisions SET graph_revision=graph_revision+1
    WHERE student_account_id=NEW.student_account_id;
END;

CREATE TRIGGER IF NOT EXISTS memory_graph_revision_update_dirty
AFTER UPDATE OF graph_revision,privacy_fence_revision ON student_memory_graph_revisions
WHEN OLD.graph_revision!=NEW.graph_revision OR OLD.privacy_fence_revision!=NEW.privacy_fence_revision
BEGIN
    INSERT INTO student_memory_graph_dirty(student_account_id,graph_revision,updated_at)
    VALUES(NEW.student_account_id,NEW.graph_revision,CURRENT_TIMESTAMP)
    ON CONFLICT(student_account_id) DO UPDATE SET
        graph_revision=excluded.graph_revision, updated_at=excluded.updated_at;
END;

CREATE TRIGGER IF NOT EXISTS memory_graph_submission_insert
AFTER INSERT ON node_submissions
BEGIN
    INSERT OR IGNORE INTO student_memory_graph_revisions(student_account_id)
    SELECT i.student_account_id FROM node_instances n
    JOIN flow_instances i ON i.id=n.flow_instance_id WHERE n.id=NEW.node_instance_id;
    UPDATE student_memory_graph_revisions SET graph_revision=graph_revision+1
    WHERE student_account_id=(SELECT i.student_account_id FROM node_instances n
        JOIN flow_instances i ON i.id=n.flow_instance_id WHERE n.id=NEW.node_instance_id);
END;

CREATE TRIGGER IF NOT EXISTS memory_graph_submission_update
AFTER UPDATE ON node_submissions
WHEN OLD.attempt_no IS NOT NEW.attempt_no OR OLD.status IS NOT NEW.status
  OR OLD.payload_snapshot IS NOT NEW.payload_snapshot OR OLD.memory_fill_json IS NOT NEW.memory_fill_json
  OR OLD.submitted_at IS NOT NEW.submitted_at
BEGIN
    INSERT OR IGNORE INTO student_memory_graph_revisions(student_account_id)
    SELECT i.student_account_id FROM node_instances n
    JOIN flow_instances i ON i.id=n.flow_instance_id WHERE n.id=NEW.node_instance_id;
    UPDATE student_memory_graph_revisions
    SET graph_revision=graph_revision+1,
        privacy_fence_revision=privacy_fence_revision+CASE WHEN
            OLD.attempt_no!=NEW.attempt_no OR
            (OLD.status='approved' AND (NEW.status!='approved' OR NEW.payload_snapshot!=OLD.payload_snapshot
                OR NEW.memory_fill_json!=OLD.memory_fill_json)) THEN 1 ELSE 0 END
    WHERE student_account_id=(SELECT i.student_account_id FROM node_instances n
        JOIN flow_instances i ON i.id=n.flow_instance_id WHERE n.id=NEW.node_instance_id);
END;

CREATE TRIGGER IF NOT EXISTS memory_graph_submission_delete
AFTER DELETE ON node_submissions
BEGIN
    INSERT OR IGNORE INTO student_memory_graph_revisions(student_account_id)
    SELECT i.student_account_id FROM node_instances n
    JOIN flow_instances i ON i.id=n.flow_instance_id WHERE n.id=OLD.node_instance_id;
    UPDATE student_memory_graph_revisions
    SET graph_revision=graph_revision+1, privacy_fence_revision=privacy_fence_revision+1
    WHERE student_account_id=(SELECT i.student_account_id FROM node_instances n
        JOIN flow_instances i ON i.id=n.flow_instance_id WHERE n.id=OLD.node_instance_id);
END;

CREATE TRIGGER IF NOT EXISTS memory_graph_node_eligibility_update
AFTER UPDATE OF status,attempt_no,attempt_reset_no ON node_instances
WHEN OLD.status!=NEW.status OR OLD.attempt_no!=NEW.attempt_no OR OLD.attempt_reset_no!=NEW.attempt_reset_no
BEGIN
    INSERT OR IGNORE INTO student_memory_graph_revisions(student_account_id)
    SELECT student_account_id FROM flow_instances WHERE id=NEW.flow_instance_id;
    UPDATE student_memory_graph_revisions
    SET graph_revision=graph_revision+1,
        privacy_fence_revision=privacy_fence_revision+CASE WHEN
            OLD.status='approved' AND NEW.status!='approved' OR
            OLD.attempt_no!=NEW.attempt_no OR OLD.attempt_reset_no!=NEW.attempt_reset_no
            THEN 1 ELSE 0 END
    WHERE student_account_id=(SELECT student_account_id FROM flow_instances WHERE id=NEW.flow_instance_id);
END;

CREATE TRIGGER IF NOT EXISTS memory_graph_flow_instance_update
AFTER UPDATE OF status,completed_at ON flow_instances
WHEN OLD.status!=NEW.status OR OLD.completed_at IS NOT NEW.completed_at
BEGIN
    INSERT OR IGNORE INTO student_memory_graph_revisions(student_account_id) VALUES(NEW.student_account_id);
    UPDATE student_memory_graph_revisions
    SET graph_revision=graph_revision+1,
        privacy_fence_revision=privacy_fence_revision+CASE WHEN
            OLD.status IN ('completed','in_progress') AND NEW.status NOT IN ('completed','in_progress')
            THEN 1 ELSE 0 END
    WHERE student_account_id=NEW.student_account_id;
END;

CREATE TRIGGER IF NOT EXISTS memory_graph_flow_version_update
AFTER UPDATE OF status,config_hash ON flow_versions
WHEN OLD.status!=NEW.status OR OLD.config_hash!=NEW.config_hash
BEGIN
    INSERT OR IGNORE INTO student_memory_graph_revisions(student_account_id)
    SELECT DISTINCT i.student_account_id FROM flow_instances i WHERE i.flow_version_id=NEW.id;
    UPDATE student_memory_graph_revisions
    SET graph_revision=graph_revision+1, privacy_fence_revision=privacy_fence_revision+1
    WHERE student_account_id IN (SELECT DISTINCT i.student_account_id FROM flow_instances i
        WHERE i.flow_version_id=NEW.id);
END;

CREATE TRIGGER IF NOT EXISTS memory_graph_flow_update
AFTER UPDATE OF status,kind ON flows
WHEN OLD.status!=NEW.status OR OLD.kind!=NEW.kind
BEGIN
    INSERT OR IGNORE INTO student_memory_graph_revisions(student_account_id)
    SELECT DISTINCT i.student_account_id FROM flow_instances i
    JOIN flow_versions v ON v.id=i.flow_version_id WHERE v.flow_id=NEW.id;
    UPDATE student_memory_graph_revisions
    SET graph_revision=graph_revision+1, privacy_fence_revision=privacy_fence_revision+1
    WHERE student_account_id IN (SELECT DISTINCT i.student_account_id FROM flow_instances i
        JOIN flow_versions v ON v.id=i.flow_version_id WHERE v.flow_id=NEW.id);
END;

CREATE TRIGGER IF NOT EXISTS memory_graph_roster_insert
AFTER INSERT ON flow_roster_entries
BEGIN
    INSERT OR IGNORE INTO student_memory_graph_revisions(student_account_id)
    SELECT DISTINCT i.student_account_id FROM flow_instances i
    JOIN flow_versions v ON v.id=i.flow_version_id WHERE v.flow_id=NEW.flow_id;
    UPDATE student_memory_graph_revisions SET graph_revision=graph_revision+1
    WHERE student_account_id IN (SELECT DISTINCT i.student_account_id FROM flow_instances i
        JOIN flow_versions v ON v.id=i.flow_version_id WHERE v.flow_id=NEW.flow_id);
END;

CREATE TRIGGER IF NOT EXISTS memory_graph_roster_update
AFTER UPDATE OF status,student_no,name,flow_id ON flow_roster_entries
WHEN OLD.status!=NEW.status OR OLD.student_no!=NEW.student_no
  OR OLD.name!=NEW.name OR OLD.flow_id!=NEW.flow_id
BEGIN
    INSERT OR IGNORE INTO student_memory_graph_revisions(student_account_id)
    SELECT DISTINCT i.student_account_id FROM flow_instances i
    JOIN flow_versions v ON v.id=i.flow_version_id WHERE v.flow_id IN (OLD.flow_id,NEW.flow_id);
    UPDATE student_memory_graph_revisions
    SET graph_revision=graph_revision+1, privacy_fence_revision=privacy_fence_revision+1
    WHERE student_account_id IN (SELECT DISTINCT i.student_account_id FROM flow_instances i
        JOIN flow_versions v ON v.id=i.flow_version_id WHERE v.flow_id IN (OLD.flow_id,NEW.flow_id));
END;

CREATE TRIGGER IF NOT EXISTS memory_graph_roster_delete
AFTER DELETE ON flow_roster_entries
BEGIN
    INSERT OR IGNORE INTO student_memory_graph_revisions(student_account_id)
    SELECT DISTINCT i.student_account_id FROM flow_instances i
    JOIN flow_versions v ON v.id=i.flow_version_id WHERE v.flow_id=OLD.flow_id;
    UPDATE student_memory_graph_revisions
    SET graph_revision=graph_revision+1, privacy_fence_revision=privacy_fence_revision+1
    WHERE student_account_id IN (SELECT DISTINCT i.student_account_id FROM flow_instances i
        JOIN flow_versions v ON v.id=i.flow_version_id WHERE v.flow_id=OLD.flow_id);
END;

CREATE TRIGGER IF NOT EXISTS memory_graph_outbox_insert
AFTER INSERT ON memory_flow_event_outbox
WHEN NEW.student_account_id IS NOT NULL
BEGIN
    INSERT OR IGNORE INTO student_memory_graph_revisions(student_account_id)
    VALUES(NEW.student_account_id);
    UPDATE student_memory_graph_revisions SET graph_revision=graph_revision+1,
        privacy_fence_revision=privacy_fence_revision+CASE WHEN
            NEW.event_type='memory.source_invalidated' THEN 1 ELSE 0 END
    WHERE student_account_id=NEW.student_account_id;
END;

CREATE TRIGGER IF NOT EXISTS memory_graph_flow_instance_delete
BEFORE DELETE ON flow_instances
BEGIN
    INSERT OR IGNORE INTO student_memory_graph_revisions(student_account_id) VALUES(OLD.student_account_id);
    UPDATE student_memory_graph_revisions
    SET graph_revision=graph_revision+1, privacy_fence_revision=privacy_fence_revision+1
    WHERE student_account_id=OLD.student_account_id;
END;

CREATE TRIGGER IF NOT EXISTS memory_graph_node_delete
BEFORE DELETE ON node_instances
BEGIN
    INSERT OR IGNORE INTO student_memory_graph_revisions(student_account_id)
    SELECT student_account_id FROM flow_instances WHERE id=OLD.flow_instance_id;
    UPDATE student_memory_graph_revisions
    SET graph_revision=graph_revision+1, privacy_fence_revision=privacy_fence_revision+1
    WHERE student_account_id=(SELECT student_account_id FROM flow_instances WHERE id=OLD.flow_instance_id);
END;

CREATE TRIGGER IF NOT EXISTS memory_graph_outbox_update
AFTER UPDATE OF status,payload_json ON memory_flow_event_outbox
WHEN (OLD.status!=NEW.status OR OLD.payload_json!=NEW.payload_json)
  AND NEW.student_account_id IS NOT NULL
BEGIN
    INSERT OR IGNORE INTO student_memory_graph_revisions(student_account_id)
    VALUES(NEW.student_account_id);
    UPDATE student_memory_graph_revisions
    SET graph_revision=graph_revision+1,
        privacy_fence_revision=privacy_fence_revision+CASE WHEN
            NEW.event_type='memory.source_invalidated' THEN 1 ELSE 0 END
    WHERE student_account_id=NEW.student_account_id;
END;

CREATE TRIGGER IF NOT EXISTS memory_graph_outbox_delete
AFTER DELETE ON memory_flow_event_outbox
WHEN OLD.student_account_id IS NOT NULL
BEGIN
    INSERT OR IGNORE INTO student_memory_graph_revisions(student_account_id)
    VALUES(OLD.student_account_id);
    UPDATE student_memory_graph_revisions
    SET graph_revision=graph_revision+1,
        privacy_fence_revision=privacy_fence_revision+CASE WHEN
            OLD.event_type='memory.source_invalidated' THEN 1 ELSE 0 END
    WHERE student_account_id=OLD.student_account_id;
END;

CREATE TABLE IF NOT EXISTS student_uploaded_files (
    id TEXT PRIMARY KEY,
    node_instance_id TEXT NOT NULL REFERENCES node_instances(id) ON DELETE CASCADE,
    student_account_id INTEGER NOT NULL REFERENCES student_accounts(id) ON DELETE CASCADE,
    submission_id TEXT REFERENCES node_submissions(id) ON DELETE SET NULL,
    storage_key TEXT NOT NULL UNIQUE,
    original_name TEXT NOT NULL,
    content_type TEXT NOT NULL,
    size_bytes INTEGER NOT NULL CHECK (size_bytes >= 0),
    sha256 TEXT NOT NULL,
    etag TEXT NOT NULL,
    page_count INTEGER NOT NULL DEFAULT 1 CHECK(page_count > 0),
    display_order INTEGER NOT NULL DEFAULT 0 CHECK(display_order >= 0),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS node_template_download_events (
    node_instance_id TEXT NOT NULL REFERENCES node_instances(id) ON DELETE CASCADE,
    template_asset_id TEXT NOT NULL,
    asset_kind TEXT NOT NULL DEFAULT 'template' CHECK (asset_kind = 'template'),
    student_account_id INTEGER NOT NULL REFERENCES student_accounts(id) ON DELETE CASCADE,
    downloaded_at TEXT NOT NULL,
    PRIMARY KEY(node_instance_id, template_asset_id),
    FOREIGN KEY(template_asset_id, asset_kind) REFERENCES flow_assets(id, asset_kind) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS receiver_uploaded_files (
    id TEXT PRIMARY KEY,
    node_instance_id TEXT NOT NULL REFERENCES node_instances(id) ON DELETE CASCADE,
    receiver_user_id TEXT NOT NULL,
    receiver_user_generation TEXT NOT NULL,
    submission_id TEXT REFERENCES node_submissions(id) ON DELETE SET NULL,
    storage_key TEXT NOT NULL UNIQUE,
    original_name TEXT NOT NULL,
    content_type TEXT NOT NULL,
    size_bytes INTEGER NOT NULL CHECK (size_bytes >= 0),
    sha256 TEXT NOT NULL,
    etag TEXT NOT NULL,
    page_count INTEGER NOT NULL DEFAULT 1 CHECK(page_count > 0),
    display_order INTEGER NOT NULL DEFAULT 0 CHECK(display_order >= 0),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS receiver_template_download_events (
    node_instance_id TEXT NOT NULL REFERENCES node_instances(id) ON DELETE CASCADE,
    template_asset_id TEXT NOT NULL,
    receiver_user_id TEXT NOT NULL,
    receiver_user_generation TEXT NOT NULL,
    downloaded_at TEXT NOT NULL,
    PRIMARY KEY(node_instance_id, template_asset_id, receiver_user_id, receiver_user_generation)
);

CREATE INDEX IF NOT EXISTS idx_receiver_files_node
    ON receiver_uploaded_files(node_instance_id, receiver_user_id, receiver_user_generation);

CREATE INDEX IF NOT EXISTS idx_receiver_files_submission
    ON receiver_uploaded_files(submission_id);

CREATE INDEX IF NOT EXISTS idx_receiver_template_download_events
    ON receiver_template_download_events(node_instance_id, receiver_user_id, receiver_user_generation);

CREATE TRIGGER IF NOT EXISTS memory_graph_uploaded_file_update
AFTER UPDATE ON student_uploaded_files
BEGIN
    INSERT OR IGNORE INTO student_memory_graph_revisions(student_account_id)
    VALUES(NEW.student_account_id);
    UPDATE student_memory_graph_revisions
    SET graph_revision=graph_revision+1, privacy_fence_revision=privacy_fence_revision+1
    WHERE student_account_id=NEW.student_account_id;
END;

CREATE TRIGGER IF NOT EXISTS memory_graph_uploaded_file_delete
AFTER DELETE ON student_uploaded_files
BEGIN
    INSERT OR IGNORE INTO student_memory_graph_revisions(student_account_id)
    VALUES(OLD.student_account_id);
    UPDATE student_memory_graph_revisions
    SET graph_revision=graph_revision+1, privacy_fence_revision=privacy_fence_revision+1
    WHERE student_account_id=OLD.student_account_id;
END;

CREATE INDEX IF NOT EXISTS idx_template_download_events_student
    ON node_template_download_events(student_account_id, node_instance_id);

CREATE INDEX IF NOT EXISTS idx_uploaded_files_node
    ON student_uploaded_files(node_instance_id, student_account_id);

CREATE INDEX IF NOT EXISTS idx_uploaded_files_submission
    ON student_uploaded_files(submission_id);

CREATE TABLE IF NOT EXISTS audit_runs (
    submission_id TEXT PRIMARY KEY REFERENCES node_submissions(id) ON DELETE CASCADE,
    steps_json TEXT NOT NULL,
    step_index INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL CHECK (status IN ('active', 'completed', 'rejected', 'cancelled'))
);

""" + AUDIT_JOBS_SCHEMA + """

CREATE INDEX IF NOT EXISTS idx_audit_jobs_claim
    ON audit_jobs(status, next_attempt_at, created_at);

CREATE INDEX IF NOT EXISTS idx_audit_jobs_node
    ON audit_jobs(node_instance_id);

CREATE INDEX IF NOT EXISTS idx_audit_jobs_script_status
    ON audit_jobs(script_id, status);

CREATE TABLE IF NOT EXISTS audit_script_runtime_states (
    script_id TEXT PRIMARY KEY,
    generation INTEGER NOT NULL CHECK (generation > 0),
    content_hash TEXT NOT NULL,
    source_hash TEXT NOT NULL,
    config_hash TEXT NOT NULL,
    max_concurrency INTEGER NOT NULL CHECK (max_concurrency BETWEEN 1 AND 32),
    status TEXT NOT NULL CHECK (status IN ('ready', 'updating', 'error')),
    error_message TEXT,
    updated_by INTEGER REFERENCES teacher_accounts(id),
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_model_cards (
    id TEXT PRIMARY KEY,
    vendor TEXT NOT NULL,
    name TEXT NOT NULL,
    api_url TEXT NOT NULL,
    encrypted_api_key TEXT NOT NULL,
    model TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS node_deadline_overrides (
    flow_instance_id TEXT NOT NULL REFERENCES flow_instances(id) ON DELETE CASCADE,
    node_key TEXT NOT NULL,
    deadline_at TEXT NOT NULL,
    reason TEXT NOT NULL,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY(flow_instance_id, node_key)
);
"""


def get_connection() -> sqlite3.Connection:
    database_path = Path(settings.database_path)
    database_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(database_path, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA journal_mode = WAL")
    return connection


def _apply_memory_fill_migration(connection: sqlite3.Connection) -> None:
    migration_id = "20261201_memory_agent_fill"
    columns = {row["name"] for row in connection.execute("PRAGMA table_info(node_drafts)")}
    if "memory_fill_json" not in columns:
        connection.execute("ALTER TABLE node_drafts ADD COLUMN memory_fill_json TEXT NOT NULL DEFAULT '{}'")
    if "revision" not in columns:
        connection.execute(
            "ALTER TABLE node_drafts ADD COLUMN revision INTEGER NOT NULL DEFAULT 0 CHECK(revision >= 0)"
        )
    submissions = {row["name"] for row in connection.execute("PRAGMA table_info(node_submissions)")}
    if "memory_fill_json" not in submissions:
        connection.execute(
            "ALTER TABLE node_submissions ADD COLUMN memory_fill_json TEXT NOT NULL DEFAULT '{}'"
        )
    if connection.execute("SELECT 1 FROM schema_migrations WHERE id=?", (migration_id,)).fetchone() is None:
        connection.execute("INSERT INTO schema_migrations (id,applied_at) VALUES (?,?)",
                           (migration_id, datetime.now(UTC).isoformat()))


def _apply_unified_memory_fill_identity_migration(connection: sqlite3.Connection) -> None:
    """Make memory-fill queues addressable by a canonical user generation.

    Existing deployments created these tables with a non-null legacy student FK.
    Rebuild only those tables, copy every existing column, and leave old rows on
    the compatibility path. No student account is synthesized for new rows.
    """
    migration_id = "20261228_unified_memory_fill_identity"
    definitions = {
        "memory_prefill_jobs": """
            CREATE TABLE memory_prefill_jobs (
                id TEXT PRIMARY KEY,
                node_instance_id TEXT NOT NULL REFERENCES node_instances(id) ON DELETE CASCADE,
                student_account_id INTEGER REFERENCES student_accounts(id) ON DELETE CASCADE,
                user_id TEXT, user_generation TEXT, assignment_revision INTEGER,
                attempt_no INTEGER NOT NULL CHECK(attempt_no >= 0),
                status TEXT NOT NULL CHECK(status IN ('queued','running','completed','failed')),
                attempts INTEGER NOT NULL DEFAULT 0 CHECK(attempts >= 0),
                lease_token TEXT, lease_until TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                UNIQUE(node_instance_id, student_account_id, attempt_no),
                CHECK ((user_id IS NULL) = (user_generation IS NULL)),
                CHECK (student_account_id IS NOT NULL OR user_id IS NOT NULL)
            )""",
        "memory_fill_operations": """
            CREATE TABLE memory_fill_operations (
                id TEXT PRIMARY KEY, operation_id TEXT NOT NULL,
                node_instance_id TEXT NOT NULL REFERENCES node_instances(id) ON DELETE CASCADE,
                student_account_id INTEGER REFERENCES student_accounts(id) ON DELETE CASCADE,
                user_id TEXT, user_generation TEXT, assignment_revision INTEGER,
                operation_kind TEXT NOT NULL CHECK(operation_kind IN ('form','workbook')),
                status TEXT NOT NULL CHECK(status IN ('queued','running','ready','applied','failed','cancelled','expired')),
                request_json TEXT NOT NULL, scope_json TEXT NOT NULL, preview_json TEXT, receipt_json TEXT,
                lease_token TEXT, lease_until TEXT, error_code TEXT,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL, expires_at TEXT NOT NULL,
                UNIQUE(node_instance_id, student_account_id, operation_id),
                CHECK ((user_id IS NULL) = (user_generation IS NULL)),
                CHECK (student_account_id IS NOT NULL OR user_id IS NOT NULL)
            )""",
        "memory_fill_apply_jobs": """
            CREATE TABLE memory_fill_apply_jobs (
                id TEXT PRIMARY KEY,
                node_instance_id TEXT NOT NULL REFERENCES node_instances(id) ON DELETE CASCADE,
                student_account_id INTEGER REFERENCES student_accounts(id) ON DELETE CASCADE,
                user_id TEXT, user_generation TEXT, assignment_revision INTEGER,
                operation_id TEXT NOT NULL, request_json TEXT NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('queued','running','completed','failed')),
                attempts INTEGER NOT NULL DEFAULT 0 CHECK(attempts >= 0), lease_token TEXT, lease_until TEXT,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                UNIQUE(node_instance_id, student_account_id, operation_id),
                CHECK ((user_id IS NULL) = (user_generation IS NULL)),
                CHECK (student_account_id IS NOT NULL OR user_id IS NOT NULL)
            )""",
        "memory_flow_event_outbox": """
            CREATE TABLE memory_flow_event_outbox (
                id TEXT PRIMARY KEY, event_id TEXT NOT NULL UNIQUE,
                student_account_id INTEGER REFERENCES student_accounts(id) ON DELETE CASCADE,
                user_id TEXT, user_generation TEXT, assignment_revision INTEGER,
                flow_instance_id TEXT NOT NULL REFERENCES flow_instances(id) ON DELETE CASCADE,
                node_instance_id TEXT NOT NULL REFERENCES node_instances(id) ON DELETE CASCADE,
                event_type TEXT NOT NULL CHECK(event_type IN ('memory.prefill_applied','memory.prefill_replaced','memory.reference_accepted')),
                occurred_at TEXT NOT NULL, payload_json TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','delivered')),
                attempts INTEGER NOT NULL DEFAULT 0 CHECK(attempts >= 0), created_at TEXT NOT NULL, delivered_at TEXT,
                CHECK ((user_id IS NULL) = (user_generation IS NULL)),
                CHECK (student_account_id IS NOT NULL OR user_id IS NOT NULL)
            )""",
    }
    for table, create_sql in definitions.items():
        columns = {row["name"]: row for row in connection.execute(f'PRAGMA table_info("{table}")')}
        if not columns:
            continue
        if "user_id" in columns and columns["student_account_id"]["notnull"] == 0:
            continue
        temp = table + "__legacy_identity"
        connection.execute(f'DROP TABLE IF EXISTS "{temp}"')
        indexes = [row["name"] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name=? AND sql IS NOT NULL", (table,)
        )]
        for index in indexes:
            connection.execute(f'DROP INDEX IF EXISTS "{index}"')
        connection.execute(f'ALTER TABLE "{table}" RENAME TO "{temp}"')
        connection.execute(create_sql)
        new_columns = {row["name"] for row in connection.execute(f'PRAGMA table_info("{table}")')}
        copied = [name for name in columns if name in new_columns]
        names = ",".join(f'"{name}"' for name in copied)
        connection.execute(f'INSERT INTO "{table}" ({names}) SELECT {names} FROM "{temp}"')
        connection.execute(f'DROP TABLE "{temp}"')
    connection.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_memory_prefill_user_attempt "
        "ON memory_prefill_jobs(node_instance_id,user_id,user_generation,attempt_no) "
        "WHERE user_id IS NOT NULL AND user_generation IS NOT NULL"
    )
    connection.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_memory_fill_user_operation "
        "ON memory_fill_operations(node_instance_id,user_id,user_generation,operation_id) "
        "WHERE user_id IS NOT NULL AND user_generation IS NOT NULL"
    )
    connection.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_memory_fill_apply_user_operation "
        "ON memory_fill_apply_jobs(node_instance_id,user_id,user_generation,operation_id) "
        "WHERE user_id IS NOT NULL AND user_generation IS NOT NULL"
    )
    connection.execute("CREATE INDEX IF NOT EXISTS idx_memory_prefill_queue ON memory_prefill_jobs(status,lease_until,created_at)")
    connection.execute("CREATE INDEX IF NOT EXISTS idx_memory_fill_queue ON memory_fill_operations(status,lease_until,created_at)")
    connection.execute("CREATE INDEX IF NOT EXISTS idx_memory_fill_apply_queue ON memory_fill_apply_jobs(status,lease_until,created_at)")
    connection.execute("CREATE INDEX IF NOT EXISTS idx_memory_flow_event_outbox_delivery ON memory_flow_event_outbox(status,created_at,id)")
    connection.execute("DROP TRIGGER IF EXISTS memory_graph_outbox_insert")
    connection.execute("DROP TRIGGER IF EXISTS memory_graph_outbox_update")
    connection.execute("DROP TRIGGER IF EXISTS memory_graph_outbox_delete")
    connection.execute(
        """CREATE TRIGGER memory_graph_outbox_insert
           AFTER INSERT ON memory_flow_event_outbox
           WHEN NEW.student_account_id IS NOT NULL
           BEGIN
             INSERT OR IGNORE INTO student_memory_graph_revisions(student_account_id)
             VALUES(NEW.student_account_id);
             UPDATE student_memory_graph_revisions SET graph_revision=graph_revision+1,
                 privacy_fence_revision=privacy_fence_revision+CASE
                   WHEN NEW.event_type='memory.source_invalidated' THEN 1 ELSE 0 END
             WHERE student_account_id=NEW.student_account_id;
           END"""
    )
    connection.execute(
        """CREATE TRIGGER memory_graph_outbox_update
           AFTER UPDATE OF status,payload_json ON memory_flow_event_outbox
           WHEN (OLD.status!=NEW.status OR OLD.payload_json!=NEW.payload_json)
                AND NEW.student_account_id IS NOT NULL
           BEGIN
             INSERT OR IGNORE INTO student_memory_graph_revisions(student_account_id)
             VALUES(NEW.student_account_id);
             UPDATE student_memory_graph_revisions SET graph_revision=graph_revision+1,
                 privacy_fence_revision=privacy_fence_revision+CASE
                   WHEN NEW.event_type='memory.source_invalidated' THEN 1 ELSE 0 END
             WHERE student_account_id=NEW.student_account_id;
           END"""
    )
    connection.execute(
        """CREATE TRIGGER memory_graph_outbox_delete
           AFTER DELETE ON memory_flow_event_outbox
           WHEN OLD.student_account_id IS NOT NULL
           BEGIN
             INSERT OR IGNORE INTO student_memory_graph_revisions(student_account_id)
             VALUES(OLD.student_account_id);
             UPDATE student_memory_graph_revisions SET graph_revision=graph_revision+1,
                 privacy_fence_revision=privacy_fence_revision+CASE
                   WHEN OLD.event_type='memory.source_invalidated' THEN 1 ELSE 0 END
             WHERE student_account_id=OLD.student_account_id;
           END"""
    )
    _backfill_memory_assignment_revisions(connection)
    connection.execute("INSERT OR IGNORE INTO schema_migrations (id,applied_at) VALUES (?,?)",
                       (migration_id, datetime.now(UTC).isoformat()))


def _backfill_memory_assignment_revisions(connection: sqlite3.Connection) -> None:
    """Fill queue fences once the private-task roster migration has installed them."""
    roster_columns = {row["name"] for row in connection.execute("PRAGMA table_info(flow_roster_entries)")}
    if "assignment_revision" not in roster_columns:
        return
    statements = (
        ("memory_prefill_jobs", "(SELECT flow_instance_id FROM node_instances WHERE id=memory_prefill_jobs.node_instance_id)"),
        ("memory_fill_operations", "(SELECT flow_instance_id FROM node_instances WHERE id=memory_fill_operations.node_instance_id)"),
        ("memory_fill_apply_jobs", "(SELECT flow_instance_id FROM node_instances WHERE id=memory_fill_apply_jobs.node_instance_id)"),
        ("memory_flow_event_outbox", "memory_flow_event_outbox.flow_instance_id"),
    )
    for table, instance_expr in statements:
        connection.execute(
            f"UPDATE {table} SET assignment_revision=(SELECT r.assignment_revision FROM flow_instances i "
            f"JOIN flow_roster_entries r ON r.id=i.assignment_id WHERE i.id={instance_expr}) "
            "WHERE assignment_revision IS NULL"
        )


def _apply_flow_authoring_migration(connection: sqlite3.Connection) -> None:
    """Move document authoring metadata into the native flows table.

    The browser workspace is the source of truth before save.  This migration
    only preserves already-saved legacy imports and their audit history before
    dropping the redundant import tables.
    """
    migration_id = "20261106_remove_flow_import_persistence"
    columns = {row["name"] for row in connection.execute("PRAGMA table_info(flows)")}
    additions = {
        "source_documents_json": "TEXT NOT NULL DEFAULT '[]'",
        "authoring_meta_json": "TEXT NOT NULL DEFAULT '{}'",
        "authoring_status": "TEXT NOT NULL DEFAULT 'NONE'",
        "authoring_version": "INTEGER NOT NULL DEFAULT 0",
        "authoring_request_key": "TEXT",
        "authoring_request_hash": "TEXT",
        "authoring_approved_hash": "TEXT",
        "authoring_reviewed_by": "INTEGER REFERENCES teacher_accounts(id) ON DELETE SET NULL",
        "authoring_reviewed_at": "TEXT",
        "authoring_published_version_id": "TEXT",
    }
    for name, definition in additions.items():
        if name not in columns:
            connection.execute(f"ALTER TABLE flows ADD COLUMN {name} {definition}")
    connection.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_flows_authoring_request "
        "ON flows(owner_id, authoring_request_key) WHERE authoring_request_key IS NOT NULL"
    )
    if connection.execute("SELECT 1 FROM schema_migrations WHERE id = ?", (migration_id,)).fetchone():
        return

    legacy = connection.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'flow_imports'"
    ).fetchone()
    if legacy is not None:
        imports = connection.execute("SELECT * FROM flow_imports ORDER BY created_at").fetchall()
        for row in imports:
            flow_id = row["flow_id"]
            metadata = {
                "modelCardId": row["model_card_id"],
                "extraction": json.loads(row["extraction_json"] or "{}"),
                "analysis": json.loads(row["analysis_json"] or "{}"),
                "candidate": json.loads(row["candidate_json"] or "{}"),
                "validation": json.loads(row["validation_json"] or "{}"),
                "failure": json.loads(row["failure_json"] or "null"),
                "legacyImportId": row["id"],
            }
            if flow_id and connection.execute("SELECT 1 FROM flows WHERE id = ?", (flow_id,)).fetchone():
                connection.execute(
                    """UPDATE flows SET source_documents_json = ?, authoring_meta_json = ?,
                       authoring_status = ?, authoring_version = ?, authoring_request_key = ?,
                       authoring_request_hash = ?, authoring_approved_hash = ?, authoring_reviewed_by = ?,
                       authoring_reviewed_at = ?, authoring_published_version_id = ? WHERE id = ?""",
                    (row["documents_json"], json.dumps(metadata, ensure_ascii=False, separators=(",", ":")),
                     row["status"], row["version"], row["request_key"], row["request_hash"],
                     row["approved_hash"], row["reviewed_by"], row["reviewed_at"],
                     row["published_version_id"], flow_id),
                )
                events = connection.execute(
                    "SELECT actor_id, action, snapshot_json, created_at FROM flow_import_events WHERE import_id = ?",
                    (row["id"],),
                ).fetchall()
                for event in events:
                    connection.execute(
                        """INSERT INTO audit_logs (actor_id, action, entity_type, entity_id, after_data, created_at)
                           VALUES (?, ?, 'flow', ?, ?, ?)""",
                        (event["actor_id"], "flow_authoring_" + str(event["action"]).lower(),
                         flow_id, event["snapshot_json"], event["created_at"]),
                    )
            else:
                connection.execute(
                    """INSERT INTO audit_logs (actor_id, action, entity_type, entity_id, after_data, reason, created_at)
                       VALUES (?, 'flow_authoring_orphaned', 'flow_import', ?, ?, ?, ?)""",
                    (str(row["owner_id"]), str(row["id"]), json.dumps(metadata, ensure_ascii=False),
                     "legacy import had no saved OA flow", row["updated_at"]),
                )
        connection.execute("DROP TABLE IF EXISTS flow_import_events")
        connection.execute("DROP TABLE IF EXISTS flow_imports")
    connection.execute(
        "INSERT INTO schema_migrations (id, applied_at) VALUES (?, ?)",
        (migration_id, datetime.now(UTC).isoformat()),
    )
    connection.commit()


def _apply_flow_authoring_metadata_compaction(connection: sqlite3.Connection) -> None:
    """Remove candidate fields duplicated by the native OA flow columns."""
    migration_id = "20261107_compact_flow_authoring_metadata"
    if connection.execute("SELECT 1 FROM schema_migrations WHERE id = ?", (migration_id,)).fetchone():
        return
    connection.execute("BEGIN IMMEDIATE")
    rows = connection.execute(
        "SELECT id, authoring_meta_json FROM flows WHERE authoring_meta_json IS NOT NULL"
    ).fetchall()
    for row in rows:
        try:
            metadata = json.loads(row["authoring_meta_json"] or "{}")
        except (TypeError, ValueError):
            continue
        candidate = metadata.get("candidate")
        if not isinstance(candidate, dict):
            continue
        metadata["candidate"] = {
            key: value for key, value in candidate.items()
            if key not in {"title", "description", "config"}
        }
        connection.execute(
            "UPDATE flows SET authoring_meta_json = ? WHERE id = ?",
            (json.dumps(metadata, ensure_ascii=False, separators=(",", ":")), row["id"]),
        )
    connection.execute(
        "INSERT INTO schema_migrations (id, applied_at) VALUES (?, ?)",
        (migration_id, datetime.now(UTC).isoformat()),
    )
    connection.commit()


def _apply_answer_sheet_context_migration(connection: sqlite3.Connection) -> None:
    connection.execute("SAVEPOINT answer_sheet_context")
    try:
        for table in ("node_drafts", "node_submissions"):
            columns = {r["name"] for r in connection.execute(f"PRAGMA table_info({table})")}
            if "answer_sheet_context_json" not in columns:
                connection.execute(
                    f"ALTER TABLE {table} ADD COLUMN answer_sheet_context_json TEXT NOT NULL DEFAULT '{{}}'"
                )
    except Exception:
        connection.execute("ROLLBACK TO answer_sheet_context")
        connection.execute("RELEASE answer_sheet_context")
        raise
    connection.execute("RELEASE answer_sheet_context")


def _apply_unified_identity_anchors(connection: sqlite3.Connection) -> None:
    for table in ("student_accounts", "teacher_accounts"):
        columns = {row["name"] for row in connection.execute(f"PRAGMA table_info({table})")}
        for column in ("user_id", "user_generation"):
            if column not in columns:
                connection.execute(f"ALTER TABLE {table} ADD COLUMN {column} TEXT")
        connection.execute(
            f"""CREATE UNIQUE INDEX IF NOT EXISTS idx_{table}_unified_user
                ON {table}(user_id, user_generation) WHERE user_id IS NOT NULL"""
        )


def _apply_manual_review_operation_migration(connection: sqlite3.Connection) -> None:
    """Add the idempotency key used by manual review decisions."""
    columns = {row["name"] for row in connection.execute("PRAGMA table_info(audit_manual_reviews)")}
    if "operation_id" not in columns:
        connection.execute("ALTER TABLE audit_manual_reviews ADD COLUMN operation_id TEXT")
    connection.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_audit_manual_reviews_operation "
        "ON audit_manual_reviews(node_instance_id, operation_id) WHERE operation_id IS NOT NULL"
    )


def initialize_database() -> None:
    with get_connection() as connection:
        _apply_node_submissions_rename(connection)
        _apply_flow_groups_rename(connection)
        _apply_node_deadline_overrides_rename(connection)
        _apply_student_uploaded_files_rename(connection)
        _apply_teacher_drive_files_rename(connection)
        _apply_node_template_download_events_rename(connection)
        rename_audit_tables(connection)
        rename_manual_audit_tables(connection)
        connection.executescript(SCHEMA)
        _apply_manual_review_operation_migration(connection)
        _apply_answer_sheet_context_migration(connection)
        _apply_memory_fill_migration(connection)
        _apply_unified_memory_fill_identity_migration(connection)
        _apply_flow_authoring_migration(connection)
        _apply_flow_authoring_metadata_compaction(connection)
        from app.core.psychology_removal_migration import remove_psychology_workflows
        remove_psychology_workflows(connection)
        _apply_student_progress_risk_migration(connection)
        _apply_student_risk_refresh_removal(connection)
        _apply_student_progress_snapshot_removal(connection)
        _apply_registration_allowlist_migration(connection)
        from app.services.sms_recovery import initialize_sms_schema
        initialize_sms_schema(connection)
        _apply_super_admin_role_migration(connection)
        apply_teacher_session_auth_method(connection)
        _apply_teacher_invitation_migration(connection)
        _apply_student_password_change_migration(connection)
        teacher_columns = {row['name'] for row in connection.execute('PRAGMA table_info(teacher_accounts)')}
        if 'must_change_password' not in teacher_columns:
            connection.execute('ALTER TABLE teacher_accounts ADD COLUMN must_change_password INTEGER NOT NULL DEFAULT 0 CHECK (must_change_password IN (0, 1))')
        _apply_flow_owner_migration(connection)
        _apply_workflow_groups_migration(connection)
        _apply_scan_file_metadata_migration(connection)
        _apply_flow_preview_migration(connection)
        _apply_unified_identity_anchors(connection)
        from app.repositories.administrator_roles import (
            initialize as initialize_administrator_roles,
        )
        initialize_administrator_roles(connection)
        student_session_columns = {row["name"] for row in connection.execute("PRAGMA table_info(student_sessions)")}
        if "auth_method" not in student_session_columns:
            connection.execute("ALTER TABLE student_sessions ADD COLUMN auth_method TEXT NOT NULL DEFAULT 'legacy_unknown'")
        _apply_audit_hot_reload_migration(connection)
        columns = {row["name"] for row in connection.execute("PRAGMA table_info(node_instances)")}
        if "attempt_reset_no" not in columns:
            connection.execute("ALTER TABLE node_instances ADD COLUMN attempt_reset_no INTEGER NOT NULL DEFAULT 0")
        if "or_winner_node_key" not in columns:
            connection.execute("ALTER TABLE node_instances ADD COLUMN or_winner_node_key TEXT")
    from app.core.flow_consolidation import migrate_flow_tables
    with get_connection() as connection:
        migrate_flow_tables(connection)
    _initialize_super_admin()
    from app.services.audit_model_connections import (
        initialize_model_billing,
        initialize_model_connections,
        initialize_model_thinking,
    )
    initialize_model_connections()
    initialize_model_thinking()
    initialize_model_billing()
    from app.services.model_ownership import initialize_model_ownership
    initialize_model_ownership()
    from app.services.node_models import initialize_node_models
    initialize_node_models()
    with get_connection() as connection:
        _apply_audit_model_bindings_removal(connection)
    from app.core.node_configuration_migration import migrate_node_configuration
    with get_connection() as connection:
        migrate_node_configuration(connection)
    from app.core.flow_template_migration import migrate_flow_templates
    with get_connection() as connection:
        migrate_flow_templates(connection)
    with get_connection() as connection:
        _apply_share_tokens_removal(connection)
    from app.core.answer_sheet_migration import migrate_answer_sheets
    with get_connection() as connection:
        migrate_answer_sheets(connection)
    from app.core.flow_asset_reference_migration import migrate_flow_asset_references
    with get_connection() as connection:
        migrate_flow_asset_references(connection)
    from app.core.extension_migration import migrate_extensions_to_json
    migrate_extensions_to_json()
    from app.core.extension_migration import enforce_restore_fences
    enforce_restore_fences()
    with get_connection() as connection:
        migrate_audit_jobs(connection)
    with get_connection() as connection:
        remove_manual_source_reviews(connection)
    with get_connection() as connection:
        remove_manual_node_rejections(connection)
    # The confirmation migration reads flow_roster_entries.assignment_revision.
    # Older deployments reach this point before the private-task migration has
    # added that column, so install the canonical assignment columns first.
    from app.core.private_task_migration import migrate_private_tasks
    migrate_private_tasks()
    from app.core.memory_consistency_migration import ensure_confirmations
    ensure_confirmations()
    # Table-rebuilding migrations can remove triggers. Reinstall the current
    # definitions only after all source schemas and migrations are available.
    with get_connection() as connection:
        for trigger in re.findall(r"CREATE TRIGGER IF NOT EXISTS (memory_graph_\w+)\b.*?END;", SCHEMA, re.DOTALL):
            connection.execute(f'DROP TRIGGER IF EXISTS "{trigger}"')
        graph_triggers = re.findall(r"CREATE TRIGGER IF NOT EXISTS memory_graph_\w+\b.*?END;", SCHEMA, re.DOTALL)
        connection.executescript("\n".join(graph_triggers))
        # Effective attachment eligibility also depends on approved manual file
        # revisions, whose tables are installed by the audit migrations.
        for table in ("audit_manual_reviews", "audit_manual_feedback", "audit_manual_feedback_files"):
            for action in ("INSERT", "UPDATE", "DELETE"):
                row = "OLD" if action == "DELETE" else "NEW"
                connection.executescript(f"""
                    CREATE TRIGGER IF NOT EXISTS memory_graph_{table}_{action.lower()}
                    AFTER {action} ON {table}
                    BEGIN
                        INSERT OR IGNORE INTO student_memory_graph_revisions(student_account_id)
                        SELECT i.student_account_id FROM node_instances n
                        JOIN flow_instances i ON i.id=n.flow_instance_id WHERE n.id={row}.node_instance_id;
                        UPDATE student_memory_graph_revisions
                        SET graph_revision=graph_revision+1, privacy_fence_revision=privacy_fence_revision+1
                        WHERE student_account_id=(SELECT i.student_account_id FROM node_instances n
                            JOIN flow_instances i ON i.id=n.flow_instance_id WHERE n.id={row}.node_instance_id);
                    END;
                """)
    # Reinstalled graph triggers must retain the NULL account guard for
    # canonical receivers; this idempotent pass does not rebuild tables again.
    migrate_private_tasks()
    with get_connection() as connection:
        _backfill_memory_assignment_revisions(connection)
    from app.core.drive_migration import migrate_drive
    migrate_drive()
    from app.core.task_visibility_migration import migrate_task_visibility
    migrate_task_visibility()
    from app.core.unified_memory_migration import migrate_unified_memory
    migrate_unified_memory()
    from app.core.flow_actor_migration import (
        migrate_export_owner_generation,
        migrate_flow_actors,
        migrate_flow_group_owner_generation,
        migrate_flow_group_owners,
    )
    migrate_flow_actors()
    migrate_export_owner_generation()
    migrate_flow_group_owners()
    migrate_flow_group_owner_generation()
    from app.core.academic_flow_identity_migration import (
        migrate_academic_flow_publishers,
        migrate_bound_student_assignments,
        repair_bound_assignment_legacy_accounts,
    )
    migrate_academic_flow_publishers()
    from app.core.flow_actor_migration import migrate_assignment_compatibility
    migrate_assignment_compatibility()
    migrate_bound_student_assignments()
    repair_bound_assignment_legacy_accounts()


def _apply_student_progress_risk_migration(connection: sqlite3.Connection) -> None:
    """Retain the historical migration marker without recreating retired tables."""
    migration_id = "20261105_student_progress_risk"
    if connection.execute(
        "SELECT 1 FROM schema_migrations WHERE id = ?", (migration_id,)
    ).fetchone():
        return
    connection.execute("BEGIN IMMEDIATE")
    connection.executescript(
        """
        CREATE INDEX IF NOT EXISTS idx_flow_instances_student_version_active
            ON flow_instances(student_account_id, flow_version_id, last_active_at DESC);
        CREATE INDEX IF NOT EXISTS idx_node_instances_flow_status
            ON node_instances(flow_instance_id, status);
        CREATE INDEX IF NOT EXISTS idx_node_submissions_node_attempt_time
            ON node_submissions(node_instance_id, attempt_no, submitted_at, status);
        """
    )
    connection.execute(
        "INSERT INTO schema_migrations (id, applied_at) VALUES (?, ?)",
        (migration_id, datetime.now(UTC).isoformat()),
    )
    connection.commit()


def _apply_student_progress_snapshot_removal(connection: sqlite3.Connection) -> None:
    """Drop the retired persisted progress snapshot cache."""
    migration_id = "20261107_remove_student_progress_snapshots"
    if connection.execute("SELECT 1 FROM schema_migrations WHERE id = ?", (migration_id,)).fetchone():
        return
    connection.execute("BEGIN IMMEDIATE")
    connection.execute("DROP TABLE IF EXISTS student_progress_snapshots")
    connection.execute(
        "INSERT INTO schema_migrations (id, applied_at) VALUES (?, ?)",
        (migration_id, datetime.now(UTC).isoformat()),
    )
    connection.commit()


def _apply_student_risk_refresh_removal(connection: sqlite3.Connection) -> None:
    """Remove the retired risk projection and persisted refresh cursor."""
    migration_id = "20261106_remove_student_risk_refresh"
    if connection.execute("SELECT 1 FROM schema_migrations WHERE id = ?", (migration_id,)).fetchone():
        return
    connection.execute("BEGIN IMMEDIATE")
    connection.execute("DROP TABLE IF EXISTS student_risk_assessments")
    connection.execute("DROP TABLE IF EXISTS student_progress_refresh_state")
    connection.execute(
        "INSERT INTO schema_migrations (id, applied_at) VALUES (?, ?)",
        (migration_id, datetime.now(UTC).isoformat()),
    )
    connection.commit()


def _apply_audit_model_bindings_removal(connection: sqlite3.Connection) -> None:
    migration_id = "20261016_remove_audit_model_bindings"
    connection.execute("BEGIN IMMEDIATE")
    if connection.execute("SELECT 1 FROM schema_migrations WHERE id = ?", (migration_id,)).fetchone():
        return
    legacy = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'audit_model_bindings'"
    ).fetchone()
    if legacy and connection.execute("SELECT 1 FROM audit_model_bindings LIMIT 1").fetchone():
        raise ValueError("旧模型绑定尚未迁移完成，删表已取消")
    connection.execute("DROP TABLE IF EXISTS audit_model_bindings")
    connection.execute("INSERT INTO schema_migrations (id, applied_at) VALUES (?, ?)",
                       (migration_id, datetime.now(UTC).isoformat()))


def _apply_share_tokens_removal(connection: sqlite3.Connection) -> None:
    migration_id = "20261015_remove_share_tokens"
    connection.execute("BEGIN IMMEDIATE")
    if connection.execute(
        "SELECT 1 FROM schema_migrations WHERE id = ?", (migration_id,)
    ).fetchone():
        return
    connection.execute("DROP TABLE IF EXISTS share_tokens")
    connection.execute(
        "INSERT INTO schema_migrations (id, applied_at) VALUES (?, ?)",
        (migration_id, datetime.now(UTC).isoformat()),
    )


def _apply_node_submissions_rename(connection: sqlite3.Connection) -> None:
    # Rename before SCHEMA creates the new table; SQLite preserves rows and
    # constraints and updates foreign-key references in the existing schema.
    legacy = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'submissions'"
    ).fetchone()
    if legacy is not None:
        connection.execute("ALTER TABLE submissions RENAME TO node_submissions")


def _apply_flow_groups_rename(connection: sqlite3.Connection) -> None:
    # Keep existing rows and constraints; rename before SCHEMA creates tables.
    legacy = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'workflow_groups'"
    ).fetchone()
    if legacy is not None:
        connection.execute("ALTER TABLE workflow_groups RENAME TO flow_groups")


def _apply_node_deadline_overrides_rename(connection: sqlite3.Connection) -> None:
    # Rename before SCHEMA creates the table, preserving all rows and constraints.
    legacy = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'student_deadline_overrides'"
    ).fetchone()
    if legacy is not None:
        connection.execute("ALTER TABLE student_deadline_overrides RENAME TO node_deadline_overrides")


def _apply_student_uploaded_files_rename(connection: sqlite3.Connection) -> None:
    # Rename before SCHEMA creates the table, preserving rows, columns and indexes.
    legacy = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'uploaded_files'"
    ).fetchone()
    if legacy is not None:
        connection.execute("ALTER TABLE uploaded_files RENAME TO student_uploaded_files")


def _apply_teacher_drive_files_rename(connection: sqlite3.Connection) -> None:
    # Rename before SCHEMA creates the table, preserving rows, columns and indexes.
    legacy = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'personal_drive_files'"
    ).fetchone()
    if legacy is not None:
        connection.execute("ALTER TABLE personal_drive_files RENAME TO teacher_drive_files")


def _apply_node_template_download_events_rename(connection: sqlite3.Connection) -> None:
    # Rename before SCHEMA creates the table, preserving rows, columns and indexes.
    legacy = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'template_download_events'"
    ).fetchone()
    if legacy is not None:
        connection.execute("ALTER TABLE template_download_events RENAME TO node_template_download_events")


def _apply_registration_allowlist_migration(connection: sqlite3.Connection) -> None:
    connection.execute("BEGIN IMMEDIATE")
    columns = {row["name"] for row in connection.execute("PRAGMA table_info(registration_allowlist)")}
    if "id" not in columns:
        connection.execute("""CREATE TABLE registration_allowlist_new (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            class_name TEXT NOT NULL DEFAULT '', student_no TEXT NOT NULL DEFAULT '',
            name TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL)""")
        connection.execute("""INSERT INTO registration_allowlist_new (student_no, name, created_at)
            SELECT COALESCE(student_no, ''), name, created_at FROM registration_allowlist""")
        connection.execute("DROP TABLE registration_allowlist")
        connection.execute("ALTER TABLE registration_allowlist_new RENAME TO registration_allowlist")
    connection.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_registration_student_no ON registration_allowlist(student_no) WHERE student_no <> ''")
    connection.execute("CREATE INDEX IF NOT EXISTS idx_registration_class ON registration_allowlist(class_name)")
    connection.execute("INSERT OR IGNORE INTO schema_migrations (id, applied_at) VALUES (?, ?)",
                       ("20260919_class_registration_allowlist", datetime.now(UTC).isoformat()))
    connection.commit()


def apply_teacher_session_auth_method(connection: sqlite3.Connection) -> None:
    columns = {row["name"] for row in connection.execute("PRAGMA table_info(teacher_sessions)")}
    if "auth_method" not in columns:
        connection.execute("""
            ALTER TABLE teacher_sessions ADD COLUMN auth_method TEXT NOT NULL DEFAULT 'legacy_unknown'
            CHECK (auth_method IN ('legacy_unknown', 'password', 'bot_sso'))
        """)


def _initialize_super_admin() -> None:
    from app.services.security import hash_password

    admins = settings.super_admins
    if not admins and settings.initial_admin_account:
        from app.core.config import SuperAdminConfig
        admins = [SuperAdminConfig(name=settings.initial_admin_name,
                                  account=settings.initial_admin_account,
                                  password=settings.initial_admin_password)]
    accounts = [admin.account for admin in admins]
    if len(accounts) != len(set(accounts)):
        raise RuntimeError("SUPER_ADMINS 中工号不能重复")
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        if not admins and not connection.execute(
            "SELECT 1 FROM teacher_accounts WHERE role = 'super_admin' AND status = 'active'"
        ).fetchone():
            raise RuntimeError("请在 backend/.env 配置 SUPER_ADMINS 管理员名单")
        now = datetime.now(UTC).isoformat()
        for admin in admins:
            name = admin.name.strip()
            if not name:
                raise RuntimeError("超级管理员姓名不能为空")
            existing = connection.execute(
                "SELECT id, name, role FROM teacher_accounts WHERE employee_no = ?", (admin.account,)
            ).fetchone()
            if existing is not None:
                if existing["name"] != name:
                    raise RuntimeError("管理员工号已属于其他姓名，请核实名单")
                if existing["role"] != "super_admin":
                    connection.execute(
                        "UPDATE teacher_accounts SET role = 'super_admin', updated_at = ? WHERE id = ?",
                        (now, existing["id"]),
                    )
                    connection.execute("DELETE FROM teacher_sessions WHERE teacher_account_id = ?", (existing["id"],))
            else:
                if not 8 <= len(admin.password) <= 128:
                    raise RuntimeError("新管理员需要配置 8 至 128 字符的初始密码")
                connection.execute(
                    "INSERT INTO teacher_accounts (employee_no, name, password_hash, status, role, created_at, updated_at) VALUES (?, ?, ?, 'active', 'super_admin', ?, ?)",
                    (admin.account, name, hash_password(admin.password), now, now),
                )


def _apply_super_admin_role_migration(connection: sqlite3.Connection) -> None:
    migration_id = "20260714_add_teacher_role_and_promote_04170"
    columns = {
        row["name"] for row in connection.execute("PRAGMA table_info(teacher_accounts)").fetchall()
    }
    if "role" not in columns:
        connection.execute(
            "ALTER TABLE teacher_accounts ADD COLUMN role TEXT NOT NULL DEFAULT 'teacher'"
        )

    applied = connection.execute(
        "SELECT 1 FROM schema_migrations WHERE id = ?", (migration_id,)
    ).fetchone()
    if applied is not None:
        return

    # A historical employee number is not an administrator grant. Existing
    # super_admin rows stay compatible; new bootstrap grants come from config.
    connection.execute(
        "INSERT INTO schema_migrations (id, applied_at) VALUES (?, ?)",
        (migration_id, datetime.now(UTC).isoformat()),
    )


def _apply_teacher_invitation_migration(connection: sqlite3.Connection) -> None:
    migration_id = "20260829_add_teacher_invitations"
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS teacher_invitations (
            id TEXT PRIMARY KEY,
            employee_no TEXT NOT NULL
                CHECK (length(employee_no) = 5 AND employee_no NOT GLOB '*[^0-9]*'),
            name TEXT NOT NULL,
            token_hash TEXT NOT NULL UNIQUE,
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'used', 'expired', 'revoked')),
            expires_at TEXT NOT NULL,
            created_by INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            used_by_teacher_id INTEGER REFERENCES teacher_accounts(id) ON DELETE SET NULL,
            used_at TEXT,
            revoked_at TEXT
            ,user_id TEXT
            ,user_generation TEXT
        );

        CREATE UNIQUE INDEX IF NOT EXISTS idx_teacher_invitations_active_employee
        ON teacher_invitations(employee_no)
        WHERE status = 'active';
        """
    )
    columns = {row["name"] for row in connection.execute("PRAGMA table_info(teacher_invitations)")}
    if "user_id" not in columns:
        connection.execute("ALTER TABLE teacher_invitations ADD COLUMN user_id TEXT")
    if "user_generation" not in columns:
        connection.execute("ALTER TABLE teacher_invitations ADD COLUMN user_generation TEXT")
    connection.execute(
        "INSERT OR IGNORE INTO schema_migrations (id, applied_at) VALUES (?, ?)",
        (migration_id, datetime.now(UTC).isoformat()),
    )


def _apply_student_password_change_migration(connection: sqlite3.Connection) -> None:
    migration_id = "20260829_add_student_password_change_requirement"
    columns = {
        row["name"]
        for row in connection.execute("PRAGMA table_info(student_accounts)").fetchall()
    }
    if "must_change_password" not in columns:
        connection.execute(
            """
            ALTER TABLE student_accounts
            ADD COLUMN must_change_password INTEGER NOT NULL DEFAULT 0
            CHECK (must_change_password IN (0, 1))
            """
        )
    connection.execute(
        "INSERT OR IGNORE INTO schema_migrations (id, applied_at) VALUES (?, ?)",
        (migration_id, datetime.now(UTC).isoformat()),
    )


def _apply_flow_owner_migration(connection: sqlite3.Connection) -> None:
    migration_id = "20260714_assign_legacy_flows_to_super_admin"
    applied = connection.execute(
        "SELECT 1 FROM schema_migrations WHERE id = ?", (migration_id,)
    ).fetchone()
    if applied is not None:
        return

    connection.execute(
        """
        UPDATE flows
        SET owner_id = CAST(
            (SELECT id FROM teacher_accounts WHERE employee_no = '04170') AS TEXT
        )
        WHERE owner_id = 'teacher-local'
          AND EXISTS (
              SELECT 1 FROM teacher_accounts WHERE employee_no = '04170'
          )
        """
    )
    connection.execute(
        "INSERT INTO schema_migrations (id, applied_at) VALUES (?, ?)",
        (migration_id, datetime.now(UTC).isoformat()),
    )


def _apply_workflow_groups_migration(connection: sqlite3.Connection) -> None:
    migration_id = "20260922_workflow_groups"
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS flow_groups (
            id TEXT PRIMARY KEY,
            owner_teacher_id INTEGER NOT NULL REFERENCES teacher_accounts(id) ON DELETE CASCADE,
            name TEXT NOT NULL CHECK(length(name) BETWEEN 1 AND 60),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(owner_teacher_id, name)
        )
        """
    )
    columns = {
        row["name"] for row in connection.execute("PRAGMA table_info(flows)").fetchall()
    }
    if "group_id" not in columns:
        connection.execute(
            "ALTER TABLE flows ADD COLUMN group_id TEXT "
            "REFERENCES flow_groups(id) ON DELETE RESTRICT"
        )
    connection.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_workflow_groups_owner_created
        ON flow_groups(owner_teacher_id, created_at, id)
        """
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS idx_flows_group_id ON flows(group_id)"
    )
    connection.execute(
        "INSERT OR IGNORE INTO schema_migrations (id, applied_at) VALUES (?, ?)",
        (migration_id, datetime.now(UTC).isoformat()),
    )


def _apply_scan_file_metadata_migration(connection: sqlite3.Connection) -> None:
    migration_id = "20260810_add_scan_file_metadata"
    columns = {
        row["name"] for row in connection.execute("PRAGMA table_info(student_uploaded_files)").fetchall()
    }
    if "page_count" not in columns:
        connection.execute(
            "ALTER TABLE student_uploaded_files ADD COLUMN page_count INTEGER NOT NULL DEFAULT 1 CHECK(page_count > 0)"
        )
    if "display_order" not in columns:
        connection.execute(
            "ALTER TABLE student_uploaded_files ADD COLUMN display_order INTEGER NOT NULL DEFAULT 0 CHECK(display_order >= 0)"
        )
    connection.execute(
        "INSERT OR IGNORE INTO schema_migrations (id, applied_at) VALUES (?, ?)",
        (migration_id, datetime.now(UTC).isoformat()),
    )


def _apply_flow_preview_migration(connection: sqlite3.Connection) -> None:
    migration_id = "20260810_add_flow_preview_scope"
    columns = {
        row["name"] for row in connection.execute("PRAGMA table_info(student_accounts)").fetchall()
    }
    if "account_kind" not in columns:
        connection.execute(
            """
            ALTER TABLE student_accounts
            ADD COLUMN account_kind TEXT NOT NULL DEFAULT 'normal'
            CHECK (account_kind IN ('normal', 'preview'))
            """
        )
    if "preview_owner_teacher_id" not in columns:
        connection.execute(
            """
            ALTER TABLE student_accounts
            ADD COLUMN preview_owner_teacher_id INTEGER REFERENCES teacher_accounts(id)
            """
        )
    session_columns = {
        row["name"] for row in connection.execute("PRAGMA table_info(flow_preview_sessions)").fetchall()
    }
    if session_columns:
        if "preview_owner_user_id" not in session_columns:
            connection.execute("ALTER TABLE flow_preview_sessions ADD COLUMN preview_owner_user_id TEXT")
        if "preview_owner_user_generation" not in session_columns:
            connection.execute("ALTER TABLE flow_preview_sessions ADD COLUMN preview_owner_user_generation TEXT")
    connection.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS idx_student_accounts_preview_owner
        ON student_accounts(preview_owner_teacher_id)
        WHERE preview_owner_teacher_id IS NOT NULL
        """
    )
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS flow_preview_sessions (
            id TEXT PRIMARY KEY,
            teacher_account_id INTEGER NOT NULL UNIQUE REFERENCES teacher_accounts(id),
            preview_owner_user_id TEXT,
            preview_owner_user_generation TEXT,
            preview_student_account_id INTEGER NOT NULL REFERENCES student_accounts(id),
            flow_id TEXT NOT NULL REFERENCES flows(id),
            flow_version_id TEXT NOT NULL UNIQUE REFERENCES flow_versions(id),
            flow_instance_id TEXT NOT NULL UNIQUE REFERENCES flow_instances(id),
            token_hash TEXT NOT NULL UNIQUE,
            status TEXT NOT NULL CHECK (status IN ('active', 'cleaning')),
            expires_at TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS idx_flow_preview_owner_user ON flow_preview_sessions"
        "(preview_owner_user_id, preview_owner_user_generation)"
        " WHERE preview_owner_user_id IS NOT NULL"
    )
    connection.execute(
        "INSERT OR IGNORE INTO schema_migrations (id, applied_at) VALUES (?, ?)",
        (migration_id, datetime.now(UTC).isoformat()),
    )


def _apply_audit_hot_reload_migration(connection: sqlite3.Connection) -> None:
    migration_id = "20260819_audit_script_hot_reload"
    columns = {
        row["name"] for row in connection.execute("PRAGMA table_info(audit_jobs)").fetchall()
    }
    if columns and "script_generation" not in columns:
        connection.execute("ALTER TABLE audit_jobs RENAME TO audit_jobs_legacy")
        connection.executescript(
            """
            CREATE TABLE audit_jobs (
                id TEXT PRIMARY KEY,
                submission_id TEXT NOT NULL UNIQUE REFERENCES node_submissions(id) ON DELETE CASCADE,
                node_instance_id TEXT NOT NULL REFERENCES node_instances(id) ON DELETE CASCADE,
                flow_id TEXT NOT NULL REFERENCES flows(id) ON DELETE CASCADE,
                node_key TEXT NOT NULL,
                script_id TEXT NOT NULL,
                script_generation INTEGER NOT NULL CHECK (script_generation > 0),
                script_content_hash TEXT NOT NULL,
                policy_generation INTEGER NOT NULL CHECK (policy_generation > 0),
                policy_hash TEXT NOT NULL,
                effective_params_json TEXT NOT NULL,
                effective_settings_json TEXT NOT NULL,
                status TEXT NOT NULL CHECK (status IN ('pending', 'running', 'succeeded', 'failed', 'cancelled')),
                attempt_count INTEGER NOT NULL DEFAULT 0,
                next_attempt_at TEXT NOT NULL,
                result_json TEXT,
                error_message TEXT,
                cancellation_reason TEXT,
                claimed_at TEXT,
                finished_at TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            INSERT INTO audit_jobs
                (id, submission_id, node_instance_id, flow_id, node_key, script_id,
                 script_generation, script_content_hash, policy_generation, policy_hash,
                 effective_params_json, effective_settings_json, status, attempt_count,
                 next_attempt_at, result_json, error_message, cancellation_reason,
                 claimed_at, finished_at, created_at, updated_at)
            SELECT j.id, j.submission_id, j.node_instance_id, v.flow_id, n.node_key,
                   j.script_id, 1, j.script_sha256, 1, '', '{}', '{}',
                   CASE WHEN j.status IN ('pending', 'running') THEN 'cancelled' ELSE j.status END,
                   j.attempt_count, j.next_attempt_at, j.result_json, j.error_message,
                   CASE WHEN j.status IN ('pending', 'running') THEN 'script_updated' END,
                   j.claimed_at,
                   CASE WHEN j.status IN ('pending', 'running') THEN j.updated_at ELSE j.finished_at END,
                   j.created_at, j.updated_at
            FROM audit_jobs_legacy j
            JOIN node_instances n ON n.id = j.node_instance_id
            JOIN flow_instances i ON i.id = n.flow_instance_id
            JOIN flow_versions v ON v.id = i.flow_version_id;
            DROP TABLE audit_jobs_legacy;
            CREATE INDEX idx_audit_jobs_claim ON audit_jobs(status, next_attempt_at, created_at);
            CREATE INDEX idx_audit_jobs_node ON audit_jobs(node_instance_id);
            CREATE INDEX idx_audit_jobs_script_status ON audit_jobs(script_id, status);
            CREATE INDEX idx_audit_jobs_policy_status ON audit_jobs(flow_id, node_key, status);
            """
        )
        connection.execute(
            """
            UPDATE node_submissions SET status = 'cancelled'
            WHERE id IN (SELECT submission_id FROM audit_jobs WHERE status = 'cancelled')
            """
        )
        connection.execute(
            """
            UPDATE node_instances SET status = 'available', approved_at = NULL
            WHERE status = 'reviewing'
              AND id IN (SELECT node_instance_id FROM audit_jobs WHERE status = 'cancelled')
            """
        )
    connection.execute("DROP TABLE IF EXISTS audit_script_versions")
    connection.execute("DROP TABLE IF EXISTS audit_scripts")
    connection.execute(
        "CREATE INDEX IF NOT EXISTS idx_audit_jobs_script_status ON audit_jobs(script_id, status)"
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS idx_audit_jobs_policy_status ON audit_jobs(flow_id, node_key, status)"
    )
    connection.execute(
        "INSERT OR IGNORE INTO schema_migrations (id, applied_at) VALUES (?, ?)",
        (migration_id, datetime.now(UTC).isoformat()),
    )
