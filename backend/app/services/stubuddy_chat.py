"""Presentation and current-authority checks for saved student conversations."""
import asyncio

from app.core.extension_state import StateConflict, StateUnavailable
from app.repositories import stubuddy, student_chat_memory
from app.repositories.assistant_context import AssistantContextConflict, AssistantAccessError, AssistantQueryUnavailable
from app.repositories.memory_agent_queries import MemoryAccessError
from app.repositories.personal_filling import FillingAccessDenied, FillingTargetUnavailable
from app.services import assistant_chat


def public_reply(reply, *, personal=False, task=False):
    refresh = task or personal or any(item["id"] == "workspace-flows" for item in reply["citations"])
    return {**reply, "citations": [], "historyMode": "refresh" if refresh else "ordinary",
            "facts": [{**fact, "basis": ""} for fact in reply["facts"]]}


def current_turn(account_id, subject, turn):
    try:
        if turn["reply"].get("historyMode") == "ordinary":
            return True
        snapshot = assistant_chat.prepare(turn["context"], "student", account_id, turn["message"], turn.get("history", []))
        memories = turn.get("memoryFingerprints", {})
        return (snapshot["verificationKey"] == turn["verificationKey"]
                and (not memories or student_chat_memory.revalidate(account_id, subject, memories)))
    except (AssistantContextConflict, AssistantAccessError, AssistantQueryUnavailable, StateConflict,
            StateUnavailable, FillingAccessDenied, FillingTargetUnavailable, KeyError, ValueError, MemoryAccessError):
        return False


async def read(account_id, *, expected_subject=None):
    row = await asyncio.to_thread(stubuddy.read_conversation, account_id)
    if expected_subject is not None and row["subjectKey"] != expected_subject:
        raise StateConflict("学生账号已变化，请刷新后重试")
    turns = []
    for turn in row["turns"]:
        if ((row["captureAllowed"] or not turn.get("memoryFingerprints"))
                and await asyncio.to_thread(current_turn, account_id, row["subjectKey"], turn)):
            reply = turn["reply"]
        else:
            reply = {**turn["reply"], "answer": "这条历史回答的任务或记忆来源已变化，请重新提问。",
                     "facts": [], "actions": [], "historyMode": "refresh"}
        turns.append({"message": turn["message"], "reply": reply})
    current = await asyncio.to_thread(stubuddy.read_conversation, account_id)
    if any(current[key] != row[key] for key in ("subjectKey", "conversationId", "revision", "captureAllowed",
                                                "continuationAllowed", "continuationEnabled")):
        raise StateConflict("StuBuddy 对话已变化，请重新读取")
    return {key: row[key] for key in (
        "conversationId", "revision", "captureEnabled", "captureAllowed", "sourceCapacityReached",
        "continuationAllowed", "continuationEnabled",
    )} | {"turns": turns}
