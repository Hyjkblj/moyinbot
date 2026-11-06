from integrations.astrbot_plugin_moyin.dialogue_state import DialogueState, DialogueStateStore, binding_version


class Clock:
    value = 100.0

    def __call__(self):
        return self.value


def test_ttl_capacity_and_copy_isolation():
    clock = Clock()
    store = DialogueStateStore(capacity=2, ttl_seconds=10, clock=clock)
    first = store.put("a", DialogueState(active_intent="list_flows", candidate_flows=[{"id": "a"}]))
    first.candidate_flows.append({"id": "mutated"})
    assert len(store.get("a").candidate_flows) == 1
    store.put("b", DialogueState())
    store.put("c", DialogueState())
    assert store.get("a") is None
    clock.value += 11
    assert store.get("b") is None


def test_revision_cas_rejects_stale_model_and_clear_invalidates():
    clock = Clock()
    store = DialogueStateStore(clock=clock)
    started = store.begin("scope", "bound-v1")
    newer = store.begin("scope", "bound-v1")
    started.active_intent = "query_progress"
    assert store.commit("scope", started, started.revision) is None
    newer.active_intent = "query_progress"
    committed = store.commit("scope", newer, newer.revision)
    assert committed is not None
    store.clear("scope")
    assert store.get("scope") is None


def test_binding_version_is_opaque_and_changes_on_rebind():
    first = binding_version({"accountId": 1, "bindingId": "b1", "boundAt": "t1"})
    second = binding_version({"accountId": 2, "bindingId": "b2", "boundAt": "t2"})
    assert first != second and len(first) == 64
    assert binding_version(None) == "unbound"
