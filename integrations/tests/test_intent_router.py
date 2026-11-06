import json

import pytest

from integrations.astrbot_plugin_moyin.intent_router import (
    InvalidModelDecision,
    IntentRouter,
    has_brand,
)


@pytest.fixture
def router():
    return IntentRouter()


@pytest.mark.parametrize("message", ["墨印能做什么", "Moyin 怎么绑定", "魔印怎么查作业"])
def test_brand_aliases_and_capability_questions(router, message):
    decision = router.classify(message)
    assert decision.intent in {"help", "binding_help"}
    assert has_brand(message)


def test_brand_mention_without_request_stays_chat(router):
    assert router.classify("我在看墨印的文档").action == "chat"


@pytest.mark.parametrize("message", ["别查我的作业", "不要关闭通知", "不要关闭作业通知", "不用开启作业通知", "不要关掉提醒", "不要绑定，但帮我查询进度，绑定码是 ABCD1234", "‘绑定账号’这几个字怎么翻译"])
def test_negation_and_quoted_language_do_not_execute(router, message):
    decision = router.classify(message)
    assert decision.action == "chat"


def test_code_extraction_is_top_level_and_bounded(router):
    decision = router.classify("帮我绑定，绑定码是 AB-CD_1234")
    assert decision.intent == "bind_account"
    assert decision.slots["binding_code"] == "AB-CD_1234"
    assert router.classify("我记得管理员说绑定码是 AB-CD_1234").action == "chat"


def test_negation_wins_before_code_extraction(router):
    assert router.classify("不要绑定，绑定码是 AB-CD_1234").action == "chat"


def test_pending_code_accepts_only_plain_original_code(router):
    state = type("State", (), {"pending_slots": {"code_kind": "binding_code"}})()
    decision = router.classify("ＡＢＣＤ＿１２３４", state=state)
    assert decision.action == "chat"  # NFKC-looking input is not consumed as a credential
    decision = router.classify("AB-CD_1234", state=state)
    assert decision.slots["binding_code"] == "AB-CD_1234"


def test_pairing_code_and_write_intents(router):
    decision = router.classify("主动通知配对码：PAIR-1234")
    assert decision.intent == "pair_notifications"
    assert decision.slots["pairing_code"] == "PAIR-1234"
    assert router.classify("我要解绑").needs_confirmation


def test_context_follow_up_and_selection(router):
    state = type("State", (), {"active_intent": "query_progress", "focus_flow_id": "flow-2"})()
    candidates = [{"flowId": "flow-1", "name": "实习周报"}, {"flowId": "flow-2", "name": "实验报告"}]
    assert router.classify("第二个", state=state, candidates=candidates).slots["flow_id"] == "flow-2"
    assert router.classify("还差几个", state=state).slots["flow_id"] == "flow-2"
    assert router.classify("这个作业还差几项", state=state).slots["flow_id"] == "flow-2"
    assert router.classify("那个流程什么时候截止", state=state).slots["flow_id"] == "flow-2"
    assert router.classify("第九个", candidates=candidates).action == "clarify"


def test_refresh_and_named_object_are_progress_queries(router):
    state = type("State", (), {"active_intent": "list_flows", "focus_flow_id": "flow-old"})()
    candidates = [{"flowId": "flow-1", "name": "实习周报"}, {"flowId": "flow-2", "name": "实验报告"}]
    assert router.classify("刷新进度", state=state).intent == "query_progress"
    result = router.classify("看实验报告现在怎么样", state=state, candidates=candidates)
    assert result.intent == "query_progress" and result.slots["flow_id"] == "flow-2"


def test_unbind_how_to_is_help_not_pending(router):
    decision = router.classify("解绑怎么操作")
    assert decision.intent == "binding_help" and not decision.needs_confirmation


def test_strict_model_json_and_state_reference(router):
    state = type("State", (), {"focus_flow_id": "flow-1"})()
    decision = router.parse_model_json(json.dumps({
        "intent": "query_progress", "object_text": "那个", "reference": "current_focus",
        "filters": {}, "evidence": [{"source": "current_user", "text": "还差几个"}],
        "needs_clarification": False,
    }), message="还差几个", state=state)
    assert decision.slots["flow_id"] == "flow-1"
    for raw in (
        "```json {\"intent\": \"list_flows\"} ```",
        '{"intent":"list_flows","accountId":"student-1"}',
        '{"intent":"list_flows","evidence":[{"source":"assistant","text":"x"}]}',
        '{"intent":"list_flows","evidence":[]}',
        '{"intent":"bind_account","evidence":[{"source":"current_user","text":"绑定"}]}',
        "not-json",
    ):
        with pytest.raises(InvalidModelDecision):
            router.parse_model_json(raw)


@pytest.mark.parametrize("message", ["怎么关闭作业通知", "怎样开启提醒", "怎么解绑", "关闭作业通知会怎样", "开启提醒有什么作用", "关闭作业通知会不会影响提交", "怎么使用绑定码 ABCD1234", "如果输入绑定码 ABCD1234 会怎样"])
def test_write_capability_questions_do_not_execute_writes(router, message):
    decision = router.classify(message)
    assert decision.intent in {"help", "binding_help"}


@pytest.mark.parametrize("message", ["他说确认解绑", "‘确认解绑’", "老师说关闭作业通知", "他说关掉提醒", "‘打开作业通知’"])
def test_reported_confirmations_and_operations_do_not_authorize(router, message):
    assert router.classify(message).action == "chat"
