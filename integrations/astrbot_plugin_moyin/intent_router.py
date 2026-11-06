from __future__ import annotations

import json
import math
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

BRAND_ALIASES = ("墨印", "moyin", "魔印")
INTENTS = frozenset({
    "help", "binding_help", "bind_account", "account_status", "list_flows",
    "query_progress", "query_deadline", "query_requirements", "inspect_memory",
    "set_notifications", "pair_notifications", "request_unbind",
    "unsupported_web_action", "clarify", "chat",
})
ACTIONS = frozenset({"execute", "clarify", "chat", "unsupported"})
MODEL_FIELDS = frozenset({"intent", "object_text", "reference", "filters", "evidence", "needs_clarification"})
EVIDENCE_SOURCES = frozenset({"current_user", "short_term_state", "candidate_list"})
MODEL_INTENTS = frozenset({"help", "binding_help", "account_status", "list_flows", "query_progress", "query_deadline", "query_requirements", "inspect_memory", "unsupported_web_action", "clarify", "chat"})
MODEL_FILTERS = frozenset({"status", "refresh"})


@dataclass(frozen=True)
class IntentDecision:
    intent: str
    action: str
    confidence: float = 1.0
    slots: Mapping[str, Any] = field(default_factory=dict)
    evidence: tuple[str, ...] = ()
    mode: str = "rule"
    needs_confirmation: bool = False
    reason: str = ""

    def __post_init__(self) -> None:
        if self.intent not in INTENTS or self.action not in ACTIONS:
            raise ValueError("unknown route")
        if not 0 <= float(self.confidence) <= 1:
            raise ValueError("confidence must be between 0 and 1")
        object.__setattr__(self, "slots", dict(self.slots))
        object.__setattr__(self, "evidence", tuple(str(x)[:240] for x in self.evidence[:5]))


class InvalidModelDecision(ValueError):
    pass


def normalize_message(message: str) -> str:
    text = unicodedata.normalize("NFKC", str(message or "")).replace("\u200b", "")
    return re.sub(r"\s+", " ", text).strip().casefold()


def _compact(message: str) -> str:
    return re.sub(r"\s+", "", normalize_message(message))


def has_brand(message: str) -> bool:
    text = _compact(message)
    return "墨印" in text or "魔印" in text or bool(re.search(r"(?<![a-z])moyin(?![a-z])", text))


def _quoted_language(text: str) -> bool:
    return bool(re.search(r"[\"“‘'「『].{0,80}(?:绑定|解绑|作业|通知).{0,80}[\"”’'」』]", text) and re.search(r"(?:怎么翻译|如何翻译|什么意思|这几个字|这个词)", text))


def _negated(text: str, words: Sequence[str]) -> bool:
    return any(re.search(rf"(?:别|不要|不用|不想|无需|禁止|暂不).{{0,6}}{re.escape(word)}", text) for word in words)


def _extract_code(message: str, labels: Sequence[str]) -> str | None:
    label = "|".join(re.escape(x) for x in labels)
    match = re.search(rf"(?:{label})\s*(?:是|为|：|:|=)?\s*([A-Za-z0-9][A-Za-z0-9_-]{{3,127}})(?![A-Za-z0-9_-])", message, re.I)
    if not match:
        return None
    value = match.group(1).strip(".,，。;；:：)]）】")
    return None if value.casefold() in {"是多少", "怎么用", "是什么", "怎么办", "一下"} else value


def _attributed_code(message: str) -> bool:
    """Reject credentials merely mentioned as quoted/recalled conversation."""
    return bool(re.search(r"(?:我记得|有人说|管理员说|他说|她说|提到|告诉我).{0,40}(?:绑定码|配对码|binding\s*code|pair(?:ing)?\s*code)", message, re.I))


def _value(candidate: Any, *keys: str) -> Any:
    if isinstance(candidate, Mapping):
        for key in keys:
            if candidate.get(key) not in (None, ""):
                return candidate[key]
    else:
        for key in keys:
            value = getattr(candidate, key, None)
            if value not in (None, ""):
                return value
    return None


def candidate_rows(candidates: Sequence[Any] | None, limit: int = 8) -> list[dict[str, str]]:
    rows = []
    for item in (candidates or ())[:limit]:
        item_id = _value(item, "flowId", "flow_id", "flowInstanceId", "id", "key")
        name = _value(item, "name", "title", "flowName", "flow_name")
        if item_id is not None or name is not None:
            rows.append({"id": str(item_id or ""), "name": str(name or "")[:160]})
    return rows


def select_candidate(message: str, candidates: Sequence[Any] | None) -> dict[str, Any] | None:
    rows = candidate_rows(candidates)
    if not rows:
        return None
    compact = _compact(message)
    ordinal = {"第一个": 1, "第二个": 2, "第三个": 3, "第四个": 4, "第五个": 5, "第六个": 6, "第七个": 7, "第八个": 8, "第九个": 9, "第十个": 10, "前一个": max(len(rows) - 1, 1), "后一个": len(rows)}
    index = None
    for phrase, value in ordinal.items():
        if phrase in compact:
            index = value
            break
    if index is None:
        match = re.search(r"第(\d{1,2})(?:个|项|条|份|号)", compact)
        index = int(match.group(1)) if match else None
    if index is None:
        return None
    if not 1 <= index <= len(rows):
        return {"candidate_index": index, "selection_invalid": True}
    row = rows[index - 1]
    return {"candidate_index": index, "flow_id": row["id"], "object_text": row["name"]}


def resolve_object(message: str, candidates: Sequence[Any] | None, focus: str = "") -> dict[str, Any]:
    """Resolve explicit names before considering an inherited business focus."""
    text = _compact(message)
    rows = candidate_rows(candidates)
    matched = [row for row in rows if row["name"] and _compact(row["name"]) in text]
    if matched:
        longest = max(len(_compact(row["name"])) for row in matched)
        matched = [row for row in matched if len(_compact(row["name"])) == longest]
        if len(matched) == 1:
            return {"flow_id": matched[0]["id"], "object_text": matched[0]["name"]}
        return {"object_text": matched[0]["name"], "ambiguous_object": True}
    # A new named object must not inherit an unrelated old flow ID.  Remove
    # conversational request words and product aliases, then retain the name.
    stripped = re.sub(r"^(?:请|麻烦|帮我|替我|墨印|魔印|moyin|那|再|现在|刚刚|一下|我想|我|查询|查看|看看|查一下|查查|刷新|看|查|有哪些|有几个|列出|的|所有|全部)+", "", text)
    if re.search(r"(?:这个|那个|该)(?:作业|流程|任务|报告)|^(?:它|这项|那项)", text):
        return {"flow_id": focus} if focus else {}
    match = re.search(r"([\w\u4e00-\u9fff]{1,40}(?:周报|报告|作业|流程|任务|申请|表单))", stripped)
    if match:
        name = match.group(1)
        if name not in {"我的作业", "我的流程", "所有作业", "所有流程", "作业", "流程", "任务", "报告", "周报"}:
            return {"object_text": name}
    return {"flow_id": focus} if focus else {}


class IntentRouter:
    def classify(self, message: str, *, state: Any | None = None, candidates: Sequence[Any] | None = None) -> IntentDecision:
        original = str(message or "").strip()
        text = _compact(original)
        if not text:
            return self._chat("empty message")
        if _quoted_language(original) or re.search(r"(?:怎么翻译|如何翻译|什么意思|这几个字)", text):
            return self._chat("quoted wording or translation question")
        if re.search(r"(?:他说|她说|老师说|有人说|举例|例如|比如).{0,60}(?:绑定|解绑|关闭|开启|关掉|打开|启用|停止|配对)", text) or re.search(r"[\"“‘'「『].{0,80}(?:绑定|解绑|配对|(?:关闭|开启|关掉|打开|启用|停止).{0,12}(?:通知|提醒)).{0,80}[\"”’'」』]", original):
            return self._chat("reported operation is not authorization")
        if _attributed_code(original):
            return self._chat("attributed credential text")
        pending_kind = str((getattr(state, "pending_slots", {}) or {}).get("code_kind", ""))
        if pending_kind in {"binding_code", "pairing_code"} and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{3,127}", original):
            slot = "binding_code" if pending_kind == "binding_code" else "pairing_code"
            intent = "bind_account" if pending_kind == "binding_code" else "pair_notifications"
            return self._decision(intent, "execute", slots={slot: original}, reason="pending code")
        # Negation and wording questions must win over credential extraction.
        if _negated(text, ("绑定", "解绑", "解除绑定", "配对")):
            return self._chat("negated account action")
        if (_negated(text, ("查作业", "查流程", "查进度", "列出作业", "关闭通知", "开启通知", "绑定", "解绑")) or re.search(r"(?:别|不要|不用|暂不).{0,8}(?:查|看|列出).{0,8}(?:作业|流程|进度)", text)) and not re.search(r"(?:帮我|请|同时|但是).{0,8}(?:看看|查看|查一下|查询).{0,8}(?:进度|截止|缺什么)", text):
            return self._chat("negated business action")
        if re.search(r"(?:别|不要|不用|不想|无需|禁止|暂不).{0,8}(?:关闭|开启|关掉|打开|启用|停止|取消).{0,12}(?:通知|提醒)", text):
            return self._chat("negated notification action")
        if re.search(r"怎么|如何|怎样|能不能|是否|会不会|有什么(?:作用|影响)|如果|假如|假设|可以.{0,20}吗", text) and re.search(r"绑定|解绑|配对|通知|提醒", text):
            return self._decision("binding_help" if re.search(r"绑定|解绑", text) else "help", "execute", reason="operation capability question")
        page = (getattr(state, "pending_slots", {}) or {}).get("page", {})
        if re.fullmatch(r"(?:请|再)?(?:下一页|上一页|继续看|还有吗)[。！!？?]*", text) and page:
            if ("下一页" in text or "继续" in text or "还有" in text) and not page.get("has_more"):
                return self._decision("clarify", "clarify", slots={"page_end": True}, reason="last page")
            offset = max(0, int(page.get("offset", 0)) + (-8 if "上一页" in text else 8))
            return self._decision(str(page.get("intent") or "list_flows"), "execute", slots={"offset": offset, "object_text": str(page.get("search") or "")}, reason="page follow-up")
        selected = select_candidate(original, candidates)
        active = str(getattr(state, "active_intent", "") or "")
        focus = str(getattr(state, "focus_flow_id", "") or "")
        if selected:
            if selected.get("selection_invalid"):
                return self._decision("clarify", "clarify", slots=selected, reason="candidate index out of range")
            if re.search(r"还差|剩余|进度|怎么样|做完|交完|审核|退回", text):
                intent = "query_progress"
            elif re.search(r"截止|到期", text):
                intent = "query_deadline"
            elif re.search(r"缺什么|缺哪些|材料|还要交", text):
                intent = "query_requirements"
            else:
                intent = active if active in {"query_progress", "query_deadline", "query_requirements"} else "query_progress"
            return self._decision(intent, "execute", slots=selected, reason="candidate selection")
        bind_code = None if _attributed_code(original) else _extract_code(original, ("绑定码", "绑定代码", "bind code"))
        if bind_code and re.search(r"绑定|bind", text):
            return self._decision("bind_account", "execute", slots={"binding_code": bind_code}, reason="binding code")
        pair_code = None if _attributed_code(original) else _extract_code(original, ("配对码", "通知配对码", "pairing code", "pair code"))
        if pair_code and re.search(r"配对|主动通知|pair|notify", text):
            return self._decision("pair_notifications", "execute", slots={"pairing_code": pair_code}, reason="pairing code")
        if re.search(r"(?:你记得我什么|你还记得我吗|我让你记住了什么|查看(?:我的|个人)?记忆|我的个人记忆|说说我的偏好|你了解我什么)", text):
            return self._decision("inspect_memory", "execute", reason="memory inspection")
        if re.fullmatch(r"(?:确认(?:一下)?解绑|确认解除绑定|确定解绑)(?:墨印|moyin|魔印|账号)?[。.!！]?", text):
            return self._decision("request_unbind", "clarify", slots={"confirmed": True}, needs_confirmation=True, reason="explicit unbind confirmation")
        if re.search(r"(?:解绑怎么操作|怎么解绑|如何解绑|怎么解除绑定|解绑流程)", text):
            return self._decision("binding_help", "execute", reason="unbind capability question")
        if re.search(r"(?:我要解绑|请帮我解绑|解除(?:我的)?绑定|解绑我的账号)", text):
            return self._decision("request_unbind", "clarify", needs_confirmation=True, reason="unbind requires confirmation")
        if re.search(r"(?:怎么绑定|如何绑定|绑定流程|墨印绑定|moyin绑定|绑定账号|绑定账户|我要绑定|帮我绑定|绑定一下)", text) and not re.search(r"绑定码|绑定代码", text):
            return self._decision("binding_help", "execute", reason="binding help")
        if re.search(r"(?:我绑定了吗|当前绑定|绑定状态|我的账号状态|我绑定了什么)", text):
            return self._decision("account_status", "execute", reason="account status")
        if re.search(r"怎么|如何|能不能|可以.{0,12}吗", text) and re.search(r"通知|提醒|配对", text):
            return self._decision("help", "execute", reason="notification capability question")
        if re.search(r"(?:关闭|停止|关掉|取消).{0,6}(?:主动通知|作业通知|消息提醒|提醒)", text):
            return self._decision("set_notifications", "execute", slots={"enabled": False}, reason="notification preference")
        if re.search(r"(?:开启|打开|启用).{0,6}(?:主动通知|作业通知|消息提醒|提醒)", text):
            return self._decision("set_notifications", "execute", slots={"enabled": True}, reason="notification preference")
        if re.search(r"(?:配对|绑定).{0,8}(?:主动通知|通知机器人|通知渠道)", text):
            return self._decision("pair_notifications", "clarify", reason="pairing code required")
        if re.search(r"(?:墨印|moyin|魔印).{0,10}(?:是什么|能做什么|怎么用|如何使用|帮助|指令)", text):
            return self._decision("help", "execute", reason="brand capability question")
        if re.search(r"(?:怎么查作业|如何查作业|怎么查看流程|怎么查流程|能查作业吗|可以查作业吗)", text):
            return self._decision("help", "execute", reason="business capability question")
        if re.search(r"(?:帮我|替我|直接).{0,10}(?:提交作业|上传文件|填写表单|打开oa|打开网页|修改密码)", text):
            return self._decision("unsupported_web_action", "unsupported", reason="web-only action")
        if re.search(r"(?:还差|剩余|完成了多少|进度|怎么样|做完了吗|交完了吗|审核状态|退回)", text) and (focus or has_brand(text) or re.search(r"作业|流程|报告|周报|任务|我的进度", text)):
            return self._decision("query_progress", "execute", slots=resolve_object(original, candidates, focus), reason="progress request")
        if re.search(r"(?:什么时候截止|截止日期|截止时间|几号截止|到期)", text) and (focus or has_brand(text) or re.search(r"作业|流程|报告|周报|任务", text)):
            return self._decision("query_deadline", "execute", slots=resolve_object(original, candidates, focus), reason="deadline request")
        if re.search(r"(?:缺什么|缺哪些|需要什么材料|还要交什么|材料清单)", text) and (focus or has_brand(text) or re.search(r"作业|流程|报告|周报|任务", text)):
            return self._decision("query_requirements", "execute", slots=resolve_object(original, candidates, focus), reason="requirements request")
        if re.search(r"(?:有哪些|我有几个|列出|查看|看看|查一下|查查|帮我查|查询).{0,8}(?:作业|流程|任务|待办|报告|周报)", text) and not re.search(r"(?:进度|截止|缺什么|缺哪些|材料清单|怎么样|做完)", text):
            target = resolve_object(original, candidates)
            return self._decision("query_progress" if target else "list_flows", "execute", slots=target, reason="flow list request")
        return self._chat("no bounded Moyin intent")

    def parse_model_json(self, raw: str | Mapping[str, Any], *, message: str = "", state: Any | None = None, candidates: Sequence[Any] | None = None) -> IntentDecision:
        if isinstance(raw, Mapping):
            value = dict(raw)
        else:
            text = str(raw or "").strip()
            if text.startswith("```") or text.endswith("```"):
                raise InvalidModelDecision("code fences are not accepted")
            try:
                value = json.loads(text)
            except (TypeError, json.JSONDecodeError) as exc:
                raise InvalidModelDecision("invalid JSON") from exc
        if not isinstance(value, dict) or set(value) - MODEL_FIELDS:
            raise InvalidModelDecision("unknown model fields")
        intent = value.get("intent")
        if intent not in MODEL_INTENTS:
            raise InvalidModelDecision("unsupported model intent")
        object_text = value.get("object_text", "")
        reference = value.get("reference", "")
        filters = value.get("filters", {})
        evidence = value.get("evidence", [])
        needs = value.get("needs_clarification", False)
        if not isinstance(object_text, str) or len(object_text) > 160 or not isinstance(reference, str) or len(reference) > 64:
            raise InvalidModelDecision("invalid text fields")
        if not isinstance(filters, dict) or len(filters) > 8 or any(key not in MODEL_FILTERS or not isinstance(val, (str, bool, int, float)) or isinstance(val, str) and len(val) > 64 or isinstance(val, float) and not math.isfinite(val) for key, val in filters.items()) or not isinstance(evidence, list) or len(evidence) > 5 or not isinstance(needs, bool):
            raise InvalidModelDecision("invalid model fields")
        if filters.get("status"):
            needs = True  # Status filtering is not yet an advertised capability.
        evidence_text = []
        for item in evidence:
            if not isinstance(item, dict) or set(item) != {"source", "text"} or item["source"] not in EVIDENCE_SOURCES or not isinstance(item["text"], str) or len(item["text"]) > 240:
                raise InvalidModelDecision("invalid evidence item")
            evidence_text.append(item["text"])
        current_evidence = [item["text"] for item in evidence if item["source"] == "current_user"]
        if any(not sample.strip() or sample.casefold() not in str(message).casefold() for sample in current_evidence):
            raise InvalidModelDecision("current_user evidence must match this message")
        if intent in {"help", "binding_help", "account_status", "list_flows", "query_progress", "query_deadline", "query_requirements", "inspect_memory"} and not needs and (not current_evidence or any(sample.casefold() not in str(message).casefold() for sample in current_evidence)):
            raise InvalidModelDecision("current_user evidence must match this message")
        forbidden = ("accountid", "bindingid", "userid", "sender", "token", "secret", "url", "command")
        blob = json.dumps(value, ensure_ascii=False).casefold()
        if any(word in blob for word in forbidden):
            raise InvalidModelDecision("forbidden model data")
        slots = {}
        if object_text:
            slots["object_text"] = object_text
        if reference:
            slots["reference"] = reference
        if filters:
            slots["filters"] = filters
        selected = select_candidate(message, candidates)
        if selected and not selected.get("selection_invalid"):
            slots.update(selected)
        elif reference in {"current_focus", "this", "that", "it"} and getattr(state, "focus_flow_id", ""):
            slots["flow_id"] = str(state.focus_flow_id)
        action = "chat" if intent == "chat" else ("clarify" if needs or intent == "clarify" else ("unsupported" if intent == "unsupported_web_action" else "execute"))
        return IntentDecision(intent=intent, action=action, slots=slots, evidence=tuple(evidence_text), mode="model", needs_confirmation=intent == "request_unbind", reason="validated model JSON")

    @staticmethod
    def _decision(intent: str, action: str, *, slots: Mapping[str, Any] | None = None, evidence: Sequence[str] = (), needs_confirmation: bool = False, reason: str = "") -> IntentDecision:
        return IntentDecision(intent, action, slots=slots or {}, evidence=tuple(evidence), needs_confirmation=needs_confirmation, reason=reason)

    @staticmethod
    def _chat(reason: str) -> IntentDecision:
        return IntentDecision("chat", "chat", confidence=0.0, mode="none", reason=reason)

    def needs_model(self, message: str, *, state: Any | None = None) -> bool:
        """Recall uncertain domain requests without classifying every chat."""
        text = _compact(message)
        if not text or len(text) > 1200 or _quoted_language(str(message)):
            return False
        if re.search(r"(?:怎么翻译|如何翻译|什么意思|不用查|不要查|别查|不想写作业|换个话题)", text):
            return False
        if re.search(r"绑定码|配对码|password|token|secret", text, re.I):
            return False
        object_word = bool(re.search(r"作业|流程|周报|报告|待办|材料|审核|退回|截止|绑定|解绑|通知|记忆", text))
        request_word = bool(re.search(r"查|看|帮我|告诉我|还有|剩|缺|何时|什么时候|怎么样|怎样|吗|呢|能不能|可以", text))
        if object_word and request_word:
            return True
        if has_brand(text) and re.search(r"怎么|如何|是什么|能|帮助|指令", text):
            return True
        return bool(getattr(state, "focus_flow_id", "") and re.search(r"那个|这个|它|还差|还剩|第二|第[一二三四五六七八九十0-9]+|什么时候|缺啥|怎样了", text))
