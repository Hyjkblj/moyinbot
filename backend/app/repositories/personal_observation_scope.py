"""Canonical receiver authorization shared by private observation projections."""
from app.repositories.assistant_scope import MEMBER_INSTANCE, MEMBERS, actor
from app.repositories.sequence_authorization import capture_subject
from app.repositories.student_progress import _VISIBLE


def subject(account_id=None, *, user_id=None, user_generation=None):
    return capture_subject(account_id, user_id=user_id, user_generation=user_generation)


def visible_query(connection, account_id=None, *, user_id=None, user_generation=None):
    if user_id is not None or user_generation is not None:
        identity = actor(connection, account_id, user_id, user_generation)
        return (MEMBERS + """ SELECT i.id AS instance_id,i.last_active_at,i.started_at,i.completed_at,
                   v.id AS flow_version_id,v.published_at,f.id AS flow_id,f.name AS flow_name,f.owner_id
            FROM members m JOIN flow_roster_entries assignment ON assignment.id=m.member_id
            JOIN flows f ON f.id=m.flow_id AND f.status='published' AND f.kind='normal'
            JOIN flow_versions v ON v.flow_id=f.id AND v.status='published'
              AND v.version_no=(SELECT MAX(vv.version_no) FROM flow_versions vv
                               WHERE vv.flow_id=f.id AND vv.status='published')
            LEFT JOIN flow_instances i ON i.flow_version_id=v.id AND """ + MEMBER_INSTANCE + """
            WHERE m.member_key=? AND (f.authoring_mode!='simple' OR assignment.received_at IS NOT NULL)
              AND (i.id IS NULL OR i.status NOT IN ('cancelled','invalidated'))
              AND NOT EXISTS(SELECT 1 FROM flow_preview_sessions p WHERE p.flow_instance_id=i.id)
            """, (f"user:{identity['userId']}:{identity['userGeneration']}",))
    # Numeric callers are the explicit student namespace compatibility adapter.
    subject(account_id)
    return ("""SELECT a.id AS student_account_id,i.id AS instance_id,i.last_active_at,i.started_at,i.completed_at,
                   v.id AS flow_version_id,v.published_at,f.id AS flow_id,f.name AS flow_name,f.owner_id
            """ + _VISIBLE + """ AND a.id=?
              AND (i.id IS NULL OR i.status NOT IN ('cancelled','invalidated'))""", (account_id,))
