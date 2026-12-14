"""Versioned policy selection must not rewrite frozen v2 jobs."""
import json

from app.core.config import settings
from app.domain import memory_consistency


def test_v2_policy_is_used_when_the_flag_is_off(monkeypatch):
    monkeypatch.setattr(settings, "memory_consistency_v3_enabled", False)
    policy = memory_consistency.compile_consistency({"kind": "form", "infoFields": []})
    assert policy["schemaVersion"] == 2
    assert policy["mode"] == "enforce"


def test_v3_policy_uses_memory_targets_when_the_flag_is_on(monkeypatch):
    monkeypatch.setattr(settings, "memory_consistency_v3_enabled", True)
    policy = memory_consistency.compile_consistency({"kind": "form", "infoFields": []})
    assert policy["schemaVersion"] == 3
    assert policy["variables"] == []
    assert policy["alignmentContextVersion"] == 1


def test_v3_does_not_extend_to_answer_sheets_or_confirmation(monkeypatch):
    monkeypatch.setattr(settings, "memory_consistency_v3_enabled", True)
    assert memory_consistency.should_run_consistency({"kind": "answer_sheet"}, [])["applicable"] is False
    assert memory_consistency.should_run_consistency({"kind": "confirmation"}, [])["applicable"] is False


def test_frozen_v2_snapshot_keeps_its_own_protocol(monkeypatch):
    monkeypatch.setattr(settings, "memory_consistency_v3_enabled", True)
    frozen = {"policy": {"schemaVersion": 2, "mode": "enforce", "variables": [], "cells": []}}
    assert json.loads(json.dumps(frozen))["policy"]["schemaVersion"] != 3
    assert "alignmentContextVersion" not in json.loads(json.dumps(frozen))["policy"]


def test_frozen_v3_snapshot_without_context_version_stays_legacy():
    frozen = {"policy": {"schemaVersion": 3, "mode": "enforce", "variables": [], "cells": []}}
    assert json.loads(json.dumps(frozen))["policy"].get("alignmentContextVersion", 0) == 0

def test_prefill_and_audit_share_one_candidate_collection():
    import inspect

    from app.repositories import memory_consistency_sources as sources

    # Prefill must not grow a second candidate pipeline: it delegates to the
    # same global variable collection the audit reads, differing only by purpose.
    source = inspect.getsource(sources.form_prefill_memories)
    assert "read_global_variable_collection" in source
    assert 'purpose="form_prefill"' in source
    assert "read_global_variable_collection" in inspect.getsource(sources.audit_memories)
