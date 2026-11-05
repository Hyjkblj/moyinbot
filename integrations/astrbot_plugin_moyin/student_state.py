"""Small, student-scoped memory and expression state for the Moyin plugin.

The module deliberately uses only the Python standard library.  Moyin owns the
student identity; this file stores only the minimum personal state needed to
make the AstrBot conversation continuous.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_NEGATIVE_WORDS = (
    "焦虑",
    "压力",
    "崩溃",
    "烦",
    "难过",
    "害怕",
    "担心",
    "累",
    "不会",
    "做错",
    "失败",
    "来不及",
)
_POSITIVE_WORDS = (
    "完成",
    "做出来",
    "成功",
    "进步",
    "解决了",
    "开心",
    "谢谢",
    "会了",
)
_CONCISE_WORDS = ("简短", "直接", "别讲一大段", "三个要点", "少说一点")
_MEMORY_MARKERS = ("记住", "记一下", "以后记得", "请保存", "我的偏好")
_SENSITIVE_MARKERS = (
    "密码",
    "口令",
    "验证码",
    "密钥",
    "私钥",
    "api_key",
    "apikey",
    "access_token",
    "refresh_token",
    "token",
    "secret",
    "身份证",
    "银行卡",
    "手机号",
    "手机号码",
)
_SENSITIVE_PATTERNS = (
    re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"),
    re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),
)


def _now() -> datetime:
    return datetime.now(UTC)


def _timestamp(value: datetime | None = None) -> str:
    return (value or _now()).astimezone(UTC).isoformat()


def _clean_text(value: str, limit: int = 240) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return text[:limit]


def _contains_sensitive(text: str) -> bool:
    lowered = text.casefold()
    return any(marker.casefold() in lowered for marker in _SENSITIVE_MARKERS) or any(
        pattern.search(text) for pattern in _SENSITIVE_PATTERNS
    )


class StudentStateStore:
    """Persist a small, strict-per-student state file.

    Args:
        path: JSON file under AstrBot's plugin data directory.
        max_memories: Maximum explicit memories retained for each student.
    """

    def __init__(self, path: Path, max_memories: int = 24) -> None:
        self.path = Path(path)
        self.max_memories = max(1, min(int(max_memories), 100))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._data = self._read()

    def _read(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"version": 1, "students": {}}
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"version": 1, "students": {}}
        if not isinstance(value, dict) or not isinstance(value.get("students"), dict):
            return {"version": 1, "students": {}}
        value["version"] = 1
        return value

    def _student(self, student_id: str) -> dict[str, Any]:
        key = str(student_id).strip()
        if not key:
            raise ValueError("student_id is required")
        students = self._data["students"]
        entry = students.setdefault(
            key,
            {
                "preferences": {},
                "memories": [],
                "emotion": {"stress": 0.0, "warmth": 0.0, "mode": "steady"},
            },
        )
        if not isinstance(entry, dict):
            entry = {
                "preferences": {},
                "memories": [],
                "emotion": {"stress": 0.0, "warmth": 0.0, "mode": "steady"},
            }
            students[key] = entry
        if not isinstance(entry.get("preferences"), dict):
            entry["preferences"] = {}
        if not isinstance(entry.get("memories"), list):
            entry["memories"] = []
        else:
            entry["memories"] = [
                item
                for item in entry["memories"]
                if isinstance(item, dict) and isinstance(item.get("text"), str)
            ]
        if not isinstance(entry.get("emotion"), dict):
            entry["emotion"] = {"stress": 0.0, "warmth": 0.0, "mode": "steady"}
        return entry

    def _write(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=f".{self.path.name}.", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(self._data, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
        finally:
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass

    @staticmethod
    def _decay(emotion: dict[str, Any], now: datetime) -> None:
        try:
            previous = datetime.fromisoformat(str(emotion.get("updated_at", "")))
            hours = max(0.0, (now - previous).total_seconds() / 3600)
        except (TypeError, ValueError, OverflowError):
            hours = 0.0
        factor = max(0.0, 1.0 - min(hours * 0.12, 0.72))
        try:
            stress = float(emotion.get("stress", 0.0))
        except (TypeError, ValueError):
            stress = 0.0
        try:
            warmth = float(emotion.get("warmth", 0.0))
        except (TypeError, ValueError):
            warmth = 0.0
        emotion["stress"] = round(max(0.0, min(stress, 1.0)) * factor, 4)
        emotion["warmth"] = round(max(0.0, min(warmth, 1.0)) * factor, 4)

    @staticmethod
    def _mode(emotion: dict[str, Any], preferences: dict[str, Any]) -> str:
        try:
            stress = max(0.0, min(float(emotion.get("stress", 0.0)), 1.0))
        except (TypeError, ValueError):
            stress = 0.0
        try:
            warmth = max(0.0, min(float(emotion.get("warmth", 0.0)), 1.0))
        except (TypeError, ValueError):
            warmth = 0.0
        if stress >= 0.65:
            return "supportive"
        if stress >= 0.3:
            return "gentle"
        if warmth >= 0.5:
            return "encouraging"
        if preferences.get("reply_style") == "concise":
            return "focused"
        return "steady"

    def observe(self, student_id: str, message: str, now: datetime | None = None) -> dict[str, Any]:
        """Update short-lived expression state and explicit preferences.

        Args:
            student_id: Moyin account ID, never a nickname or model-generated ID.
            message: Current user message.
            now: Optional UTC time for deterministic tests.

        Returns:
            A small result describing the current expression mode and changes.
        """
        text = _clean_text(message)
        current_time = now or _now()
        entry = self._student(student_id)
        preferences = entry["preferences"]
        emotion = entry["emotion"]
        self._decay(emotion, current_time)
        changed = False
        if any(word in text for word in _NEGATIVE_WORDS):
            try:
                current_stress = float(emotion.get("stress", 0.0))
            except (TypeError, ValueError):
                current_stress = 0.0
            emotion["stress"] = min(1.0, max(0.0, current_stress) + 0.28)
            changed = True
        if any(word in text for word in _POSITIVE_WORDS):
            try:
                current_warmth = float(emotion.get("warmth", 0.0))
            except (TypeError, ValueError):
                current_warmth = 0.0
            try:
                current_stress = float(emotion.get("stress", 0.0))
            except (TypeError, ValueError):
                current_stress = 0.0
            emotion["warmth"] = min(1.0, max(0.0, current_warmth) + 0.22)
            emotion["stress"] = max(0.0, max(0.0, current_stress) - 0.1)
            changed = True
        if any(word in text for word in _CONCISE_WORDS) and preferences.get("reply_style") != "concise":
            preferences["reply_style"] = "concise"
            changed = True
        if ("详细" in text or "展开讲" in text) and preferences.get("reply_style") != "detailed":
            preferences["reply_style"] = "detailed"
            changed = True
        mode = self._mode(emotion, preferences)
        if emotion.get("mode") != mode:
            emotion["mode"] = mode
            changed = True
        emotion["updated_at"] = _timestamp(current_time)
        # Persist the timestamp even when this message does not change the
        # mode, otherwise a quiet student would keep decaying from an old
        # timestamp after a process restart.
        self._write()
        return {"mode": mode, "changed": changed, "memory_added": False}

    def remember(self, student_id: str, text: str, *, source: str = "explicit") -> bool:
        """Store one explicit memory, deduplicated inside the student's scope."""
        cleaned = _clean_text(text)
        if len(cleaned) < 2:
            return False
        if _contains_sensitive(cleaned):
            return False
        entry = self._student(student_id)
        memories = entry["memories"]
        fingerprint = cleaned.casefold()
        if any(str(item.get("text", "")).casefold() == fingerprint for item in memories):
            return False
        memories.append({"text": cleaned, "source": source, "created_at": _timestamp()})
        del memories[:-self.max_memories]
        self._write()
        return True

    def capture_explicit(self, student_id: str, message: str) -> bool:
        """Capture only messages that clearly ask the assistant to remember."""
        text = _clean_text(message)
        if "忘记" in text or not any(marker in text for marker in _MEMORY_MARKERS):
            return False
        return self.remember(student_id, text, source="explicit_message")

    def set_nickname(self, student_id: str, nickname: str) -> bool:
        value = _clean_text(nickname, 32)
        if not value:
            return False
        entry = self._student(student_id)
        if entry["preferences"].get("nickname") == value:
            return False
        entry["preferences"]["nickname"] = value
        self._write()
        return True

    def forget(self, student_id: str, index: int) -> bool:
        entry = self._student(student_id)
        if index < 1 or index > len(entry["memories"]):
            return False
        entry["memories"].pop(index - 1)
        self._write()
        return True

    def snapshot(self, student_id: str, limit: int = 8) -> dict[str, Any]:
        """Return only the current student's prompt-safe state."""
        entry = self._student(student_id)
        memories = entry["memories"][-max(1, min(int(limit), 12)) :]
        emotion = entry["emotion"]
        return {
            "preferences": dict(entry["preferences"]),
            "memories": [str(item.get("text", "")) for item in memories],
            "emotion_mode": str(emotion.get("mode", "steady")),
        }

    def list_memories(self, student_id: str) -> list[str]:
        return [str(item.get("text", "")) for item in self._student(student_id)["memories"]]

    def forget_student(self, student_id: str) -> bool:
        """Remove the compatibility cache for a revoked or replaced account."""
        key = str(student_id).strip()
        students = self._data.get("students")
        if not key or not isinstance(students, dict) or key not in students:
            return False
        del students[key]
        self._write()
        return True
