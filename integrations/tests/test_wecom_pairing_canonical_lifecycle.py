"""A legacy local pairing is not proof of a current canonical user generation."""
import pytest

from integrations.astrbot_plugin_moyin.notification_errors import (
    NotificationDeliveryError,
)
from integrations.astrbot_plugin_moyin.wecom_pairing import WecomPairingStore


def store(tmp_path):
    return WecomPairingStore(tmp_path / "pairings.db", channel_id="channel", adapter_id="adapter", bot_id="bot")


SNAPSHOT = {"binding_id": "binding", "bound_at": "2027-01-01T00:00:00Z"}
PAIR = {"moyin_user_id": "u_current", "moyin_user_generation": "g_current"}


def test_legacy_pairing_cannot_deliver_for_a_canonical_caller(tmp_path):
    saved = store(tmp_path)
    saved.confirm("external", "1", "chat", **SNAPSHOT, confirmed_by="operator", expected=None)
    with pytest.raises(NotificationDeliveryError):
        saved.resolve("external", "1", **SNAPSHOT, **PAIR)


def test_explicit_reconfirmation_updates_canonical_fields_even_when_binding_is_same(tmp_path):
    saved = store(tmp_path)
    saved.confirm("external", "1", "chat", **SNAPSHOT, confirmed_by="operator", expected=None)
    previous = saved.snapshot("1")
    saved.confirm("external", "1", "chat", **SNAPSHOT, **PAIR, confirmed_by="verified-operator", expected=previous)
    assert saved.snapshot("1")["moyin_user_id"] == PAIR["moyin_user_id"]
    assert saved.resolve("external", "1", **SNAPSHOT, **PAIR) == "chat"
    with pytest.raises(NotificationDeliveryError):
        saved.resolve("external", "1", **SNAPSHOT, **{**PAIR, "moyin_user_generation": "g_recreated"})
    with pytest.raises(NotificationDeliveryError):
        saved.resolve("external", "1", **SNAPSHOT)
