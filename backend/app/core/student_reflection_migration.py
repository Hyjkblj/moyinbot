"""Persist automatic chat memories and student-specific reflection state."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime


def migrate_student_reflection(connection: sqlite3.Connection) -> None:
    migration_id = "20261105_automatic_student_reflection"
    if connection.execute("SELECT 1 FROM schema_migrations WHERE id = ?", (migration_id,)).fetchone():
        return
    connection.execute("BEGIN IMMEDIATE")
    # Rebuild only the two constrained tables, preserving every existing row.
    # No other table holds a foreign key to these state tables.
    connection.execute("""
        CREATE TABLE student_memory_reflection_new (
            id TEXT PRIMARY KEY,
            account_id INTEGER NOT NULL REFERENCES student_accounts(id) ON DELETE CASCADE,
            memory_type TEXT NOT NULL CHECK(memory_type IN
                ('preference','fact','learning_event','goal','support_signal')),
            content_json TEXT NOT NULL,
            source_type TEXT NOT NULL CHECK(source_type IN
                ('explicit_command','confirmed_chat','business_event','manual','legacy_json','chat_extraction')),
            source_ref TEXT,
            confidence REAL NOT NULL DEFAULT 1 CHECK(confidence >= 0 AND confidence <= 1),
            status TEXT NOT NULL DEFAULT 'proposed' CHECK(status IN ('proposed','active','superseded','deleted')),
            valid_from TEXT NOT NULL, valid_until TEXT,
            consent_scope TEXT NOT NULL DEFAULT 'assistant_context',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL, deleted_at TEXT,
            version INTEGER NOT NULL DEFAULT 1
        )
    """)
    connection.execute("INSERT INTO student_memory_reflection_new SELECT * FROM student_memory")
    connection.execute("DROP TABLE student_memory")
    connection.execute("ALTER TABLE student_memory_reflection_new RENAME TO student_memory")
    connection.execute("CREATE INDEX idx_student_memory_account_status ON student_memory(account_id,status,updated_at DESC)")
    connection.execute("CREATE INDEX idx_student_memory_valid_until ON student_memory(account_id,valid_until)")
    connection.execute("""
        CREATE UNIQUE INDEX idx_student_memory_dedupe ON student_memory(account_id,memory_type,content_json)
        WHERE status <> 'deleted'
    """)
    connection.execute("""
        CREATE TABLE student_affect_reflection_new (
            account_id INTEGER PRIMARY KEY REFERENCES student_accounts(id) ON DELETE CASCADE,
            mode TEXT NOT NULL DEFAULT 'steady' CHECK(mode IN
                ('steady','focused','supportive','concerned','firm','gentle','encouraging')),
            intensity REAL NOT NULL DEFAULT 0 CHECK(intensity >= 0 AND intensity <= 1),
            reason_event_id TEXT, last_transition_at TEXT NOT NULL,
            expires_at TEXT, cooldown_until TEXT,
            manual_override INTEGER NOT NULL DEFAULT 0 CHECK(manual_override IN (0,1)),
            version INTEGER NOT NULL DEFAULT 1, updated_at TEXT NOT NULL
        )
    """)
    connection.execute("INSERT INTO student_affect_reflection_new SELECT * FROM student_affect_state")
    connection.execute("DROP TABLE student_affect_state")
    connection.execute("ALTER TABLE student_affect_reflection_new RENAME TO student_affect_state")
    connection.execute("""
        CREATE TABLE student_interaction_profiles (
            account_id INTEGER PRIMARY KEY REFERENCES student_accounts(id) ON DELETE CASCADE,
            warmth REAL NOT NULL DEFAULT .5 CHECK(warmth >= 0 AND warmth <= 1),
            directness REAL NOT NULL DEFAULT .5 CHECK(directness >= 0 AND directness <= 1),
            initiative REAL NOT NULL DEFAULT .5 CHECK(initiative >= 0 AND initiative <= 1),
            detail REAL NOT NULL DEFAULT .5 CHECK(detail >= 0 AND detail <= 1),
            enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0,1)),
            version INTEGER NOT NULL DEFAULT 1,
            last_style_seq INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL
        )
    """)
    connection.execute("""
        CREATE TABLE student_companion_turns (
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            id TEXT NOT NULL UNIQUE,
            account_id INTEGER NOT NULL REFERENCES student_accounts(id) ON DELETE CASCADE,
            binding_id TEXT NOT NULL REFERENCES wecom_identity_bindings(id) ON DELETE CASCADE,
            source_ref TEXT NOT NULL,
            user_text TEXT NOT NULL,
            assistant_text TEXT NOT NULL DEFAULT '',
            processed INTEGER NOT NULL DEFAULT 0 CHECK(processed IN (0,1)),
            discarded_reason TEXT,
            created_at TEXT NOT NULL,
            UNIQUE(binding_id,source_ref)
        )
    """)
    connection.execute("CREATE INDEX idx_student_companion_turns ON student_companion_turns(account_id,binding_id,seq DESC)")
    connection.execute("""
        CREATE TABLE student_reflections (
            id TEXT PRIMARY KEY,
            account_id INTEGER NOT NULL REFERENCES student_accounts(id) ON DELETE CASCADE,
            binding_id TEXT NOT NULL REFERENCES wecom_identity_bindings(id) ON DELETE CASCADE,
            source_key TEXT NOT NULL,
            source_turn_ids_json TEXT NOT NULL,
            evidence_json TEXT NOT NULL,
            profile_before_json TEXT NOT NULL,
            profile_after_json TEXT NOT NULL,
            result_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE(account_id,binding_id,source_key)
        )
    """)
    connection.execute("CREATE INDEX idx_student_reflections ON student_reflections(account_id,created_at DESC)")
    connection.execute("INSERT INTO schema_migrations(id,applied_at) VALUES (?,?)",
                       (migration_id, datetime.now(UTC).isoformat()))
    connection.commit()
