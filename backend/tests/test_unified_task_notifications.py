"""Real task publication must enqueue canonical notifications transactionally."""
from contextlib import closing

import pytest
from test_private_tasks import _new_task, _publish, _sample_users
from test_private_tasks import storage as storage  # noqa: PLC0414

from app.core.database import get_connection, initialize_database
from app.repositories import bot_outbox
from app.services.bot_integration import consume_bind_code, create_bind_code


@pytest.mark.parametrize("kind", ["student", "teacher"])
@pytest.mark.parametrize("revoked", ["never", "before_claim", "before_send", "revision_after_claim"])
def test_publication_outbox_delivery_respects_current_assignment(storage, kind, revoked):
    initialize_database()
    with _sample_users() as people:
        publisher, _ = people["student"][0]
        _, identity = people[kind][1]
        code, _ = create_bind_code(account_role=kind, account_id=identity["accountId"], created_by_teacher_id=1)
        consume_bind_code(code=code, corp_id="qa-notifications", platform="wecom_ai_bot", wecom_user_id="synthetic-receiver")
        task = _new_task(publisher, "通知验收")
        _publish(publisher, task, [identity["userId"]])
        bot_outbox.ingest_business_events()
        events = bot_outbox.list_events(account_role=kind, account_id=identity["accountId"])
        notices = [item for item in events if item["event_type"] == "published"]
        assert len(notices) == 1
        assert notices[0]["moyin_user_id"] == identity["userId"]
        if revoked == "before_claim":
            with closing(get_connection()) as db, db:
                db.execute("UPDATE flow_roster_entries SET status='revoked' WHERE flow_id=?", (task,))
        claims = bot_outbox.claim_events(channel_id="qa-notifications", worker_id="qa", platform="wecom_ai_bot")
        if revoked == "before_claim":
            assert claims == []
        else:
            assert len(claims) == 1
            if revoked in {"before_send", "revision_after_claim"}:
                with closing(get_connection()) as db, db:
                    if revoked == "before_send":
                        db.execute("UPDATE flow_roster_entries SET status='revoked' WHERE flow_id=?", (task,))
                    else:
                        db.execute("UPDATE flow_roster_entries SET assignment_revision=assignment_revision+1 WHERE flow_id=?", (task,))
                with pytest.raises(bot_outbox.OutboxConflictError):
                    bot_outbox.validate_delivery(claims[0]["id"], "qa")
                return
            assert bot_outbox.validate_delivery(claims[0]["id"], "qa")["valid"]
            assert bot_outbox.ack_event(claims[0]["id"], "qa")["status"] == "sent"
            assert bot_outbox.claim_events(channel_id="qa-notifications", worker_id="qa") == []
