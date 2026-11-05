"""Unmodified lightweight capture helpers from Persistent Memory v0.4.2.

MIT, commit 79498f85cf852f2e0f42fb6ac4ae3ee4c1cbbf14.
See PERSISTENT_MEMORY_LICENSE. Extracted to avoid importing optional LanceDB
and embedding clients for ordinary conversation capture. Trigger matching is
only a hint to the semantic planner; other ordinary messages are processed too.
"""

import re

OPENCLAW_METADATA_BLOCK_RE = re.compile(
    r"^(Conversation info|Sender) \(untrusted metadata\):[\s\S]*?\n\s*\n",
    re.IGNORECASE | re.MULTILINE,
)

MEMORY_TRIGGERS = [
    re.compile(r"remember|note this|don't forget|save this", re.IGNORECASE),
    re.compile(r"prefer|like|love|hate|want|need", re.IGNORECASE),
    re.compile(
        r"\b(we )?decided\b|we'?ll use|we will use|switch(ed)? to|migrate(d)? to|going forward|from now on",
        re.IGNORECASE,
    ),
    re.compile(r"my\s+\w+\s+is|call me", re.IGNORECASE),
    re.compile(r"always|never|important|key point", re.IGNORECASE),
    re.compile(r"\+\d{10,}"),
    re.compile(r"[\w.-]+@[\w.-]+\.\w+"),
    # Chinese intent
    re.compile(r"记住|记一下|别忘了|备注"),
    re.compile(r"偏好|喜好|喜歡|喜欢|討厭|讨厌|不喜歡|不喜欢|愛用|爱用|習慣|习惯"),
    re.compile(r"決定|决定|選擇了|选择了|改用|換成|换成|以後用|以后用"),
    re.compile(r"我的\S+是|叫我|稱呼|称呼"),
    re.compile(r"總是|总是|從不|从不|一直|每次都"),
    re.compile(r"重要|關鍵|关键|注意|千萬別|千万别"),
    re.compile(r"幫我|帮我|筆記|笔记|存檔|存档|存起來|存起来|重點|重点|原則|原则|底線|底线"),
]

CAPTURE_EXCLUDE_PATTERNS = [
    re.compile(
        r"\b(memory_store|memory_recall|memory_forget|memory_list|memory_stats)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(delete|remove|forget|purge|cleanup|clean up|clear)\b.*\b(memory|memories|entry|entries)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(memory|memories)\b.*\b(delete|remove|forget|purge|cleanup|clean up|clear)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bhow do i\b.*\b(delete|remove|forget|purge|cleanup|clear)\b",
        re.IGNORECASE,
    ),
    re.compile(r"(删除|刪除|清理|清除).{0,12}(记忆|記憶|memory)"),
]

def should_capture(text: str) -> bool:
    t = (text or "").strip()
    if not t:
        return False

    # Align with upstream v1.0.32: strip OpenClaw metadata blocks before capture checks.
    t = OPENCLAW_METADATA_BLOCK_RE.sub("", t).strip()
    if not t:
        return False

    has_cjk = bool(re.search(r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]", t))
    min_len = 4 if has_cjk else 10
    if len(t) < min_len or len(t) > 500:
        return False

    if "<relevant-memories>" in t:
        return False
    if t.startswith("<") and "</" in t:
        return False
    if any(pattern.search(t) for pattern in CAPTURE_EXCLUDE_PATTERNS):
        return False

    emoji_count = len(re.findall(r"[\U0001F300-\U0001FAFF]", t))
    if emoji_count > 3:
        return False

    return any(pattern.search(t) for pattern in MEMORY_TRIGGERS)

def detect_category(text: str) -> str:
    lower = (text or "").lower()

    if re.search(r"prefer|like|love|hate|want|偏好|喜歡|喜欢|討厭|讨厌|不喜歡|不喜欢|習慣|习惯", lower):
        return "preference"
    if re.search(
        r"decided|we decided|we will use|we'?ll use|switch(ed)? to|migrate(d)? to|going forward|from now on|決定|决定|選擇了|选择了|改用|換成|换成|以後用|以后用|規則|规则|流程|sop",
        lower,
    ):
        return "decision"
    if re.search(r"\+\d{10,}|@[\w.-]+\.[\w.-]+|my\s+\w+\s+is|call me|我的\S+是|叫我|稱呼|称呼", lower):
        return "entity"
    if re.search(r"\b(is|are|has|have)\b|總是|总是|從不|从不|一直|每次都", lower):
        return "fact"
    return "other"
