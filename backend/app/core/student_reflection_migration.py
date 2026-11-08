"""Historical migration marker; companion persistence now lives in JSON.

The former tables are imported by extension_migration before being retired.
Calling this compatibility entry point must never recreate them.
"""
def migrate_student_reflection(connection):
    return None
