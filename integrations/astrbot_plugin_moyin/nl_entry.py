"""Safe entry filters and text extraction for Moyin natural-language routing.

The entry filter runs during AstrBot's waking check, before speech-to-text
preprocessing.  It therefore only decides whether a configured private-chat
event may reach the plugin and records whether the original top-level message
contained voice.  Intent extraction must run later, after ``PreProcessStage``
has replaced ``Record`` components with ``Plain`` components.
"""

from __future__ import annotations

import mimetypes
import os
import re
from pathlib import PurePosixPath
from typing import Any

try:
    from astrbot.core.message.components import File, Plain, Record, Reply
    from astrbot.core.star.filter.custom_filter import CustomFilter
except ImportError:  # pragma: no cover - keeps lightweight tooling importable
    File = Plain = Record = Reply = None  # type: ignore[assignment,misc]
    CustomFilter = object  # type: ignore[misc,assignment]


_configured_instance: Any | None = None
_COMMAND_RE = re.compile(r"^\s*(?:/moyin(?:\s|$)|moyin\s+(?:help|bind|notify|pair|notifications|unbind|me|flows|status|psych-import|login|open|remember|forget|emotion|companion|memory|memories)(?:\s|$))", re.IGNORECASE)


def configure(instance: Any | None) -> None:
    """Set the plugin instance used by :func:`configured_entry_filter`.

    Args:
        instance: The loaded Moyin plugin instance, or ``None`` while unloading.
    """
    global _configured_instance
    _configured_instance = instance


def is_explicit_moyin_command(text: str) -> bool:
    """Return whether text starts with the explicit Moyin command prefix.

    Args:
        text: Text to inspect.

    Returns:
        ``True`` for ``/moyin`` or ``moyin`` followed by whitespace/end of text.
    """
    return bool(_COMMAND_RE.match(str(text or "")))


def _get_config_value(config: Any, key: str, default: Any = None) -> Any:
    if config is None:
        return default
    getter = getattr(config, "get", None)
    if callable(getter):
        try:
            return getter(key, default)
        except TypeError:
            pass
    return default


def _target(instance: Any | None, config: Any) -> tuple[str, str]:
    client = getattr(instance, "client", None)
    platform = str(
        getattr(client, "platform", "")
        or _get_config_value(getattr(instance, "config", None), "platform", "")
        or _get_config_value(config, "platform", "")
    ).strip()
    adapter_id = str(
        getattr(client, "adapter_id", "")
        or _get_config_value(getattr(instance, "config", None), "adapter_id", "")
        or _get_config_value(config, "adapter_id", "")
    ).strip()
    return platform, adapter_id


def _needs_wake_prefix(config: Any) -> bool:
    platform_settings = _get_config_value(config, "platform_settings", {}) or {}
    return bool(_get_config_value(platform_settings, "friend_message_needs_wake_prefix", False))


def _is_private(event: Any) -> bool:
    method = getattr(event, "is_private_chat", None)
    return bool(method()) if callable(method) else False


def _message_components(event: Any) -> list[Any] | None:
    getter = getattr(event, "get_messages", None)
    if callable(getter):
        try:
            value = getter()
        except Exception:  # pragma: no cover - defensive for adapter event shims
            value = None
        if isinstance(value, list):
            return value
    message_obj = getattr(event, "message_obj", None)
    value = getattr(message_obj, "message", None)
    return value if isinstance(value, list) else None


def _is_component(value: Any, component_type: Any, name: str) -> bool:
    if component_type is not None and isinstance(value, component_type):
        return True
    return value.__class__.__name__ == name


def mark_voice_input(event: Any) -> bool:
    """Mark a top-level voice component before STT mutates the event.

    Args:
        event: AstrBot message event.

    Returns:
        ``True`` when a top-level ``Record`` exists. ``Reply`` contents are
        deliberately ignored because quoted audio is not the user's command.
    """
    components = _message_components(event)
    has_voice = bool(
        components
        and any(_is_component(item, Record, "Record") for item in components)
    )
    if not has_voice:
        return False
    setter = getattr(event, "set_extra", None)
    if callable(setter):
        setter("moyin_nl_top_level_voice", True)
    else:
        try:
            setattr(event, "_moyin_nl_top_level_voice", True)
        except Exception:  # pragma: no cover - exotic immutable event shim
            pass
    return True


def was_voice_input(event: Any) -> bool:
    """Return the marker written by :func:`mark_voice_input`."""
    getter = getattr(event, "get_extra", None)
    if callable(getter):
        try:
            return bool(getter("moyin_nl_top_level_voice", False))
        except TypeError:
            pass
    return bool(getattr(event, "_moyin_nl_top_level_voice", False))


def extract_user_text(event: Any) -> str:
    """Extract only the user's top-level plain text after preprocessing.

    Args:
        event: AstrBot event, usually after ``PreProcessStage``.

    Returns:
        Concatenated top-level plain text. Reply chains and their text are
        excluded. A simple fake event without message components falls back to
        ``message_str`` for unit tests and older adapters.
    """
    components = _message_components(event)
    if components is not None:
        parts = [
            str(getattr(item, "text", ""))
            for item in components
            if _is_component(item, Plain, "Plain")
            and not _is_component(item, Reply, "Reply")
        ]
        return "".join(part for part in parts if part)
    return str(getattr(event, "message_str", "") or "")


def _safe_file_name(value: Any) -> str:
    """Return a display-only basename without paths or control characters."""
    normalized = str(value or "file").replace("\\", "/")
    name = PurePosixPath(normalized).name
    name = "".join(
        char for char in name if char.isprintable() and char not in {"\x00", "\r", "\n"}
    )
    return name[:255] or "file"


def extract_file_context(event: Any) -> list[dict[str, Any]]:
    """Extract safe metadata for top-level file components.

    This function never downloads a URL or exposes a local path. It is used to
    describe an attachment to the model; file bytes remain outside the prompt.
    Reply chains are ignored because only top-level components are inspected.
    """
    components = _message_components(event)
    if components is None:
        return []
    result: list[dict[str, Any]] = []
    for item in components:
        if not _is_component(item, File, "File"):
            continue
        name = _safe_file_name(getattr(item, "name", "file"))
        extension = PurePosixPath(name).suffix.lower()
        content_type = str(
            getattr(item, "content_type", "")
            or getattr(item, "mime_type", "")
            or mimetypes.guess_type(name)[0]
            or "application/octet-stream"
        ).strip()[:160]
        local_path = str(getattr(item, "file_", "") or "")
        has_local_file = False
        size_bytes: int | None = None
        if local_path and not re.match(r"^https?://", local_path, re.IGNORECASE):
            try:
                stat = os.stat(local_path)
                if stat.st_size >= 0:
                    has_local_file = True
                    size_bytes = int(stat.st_size)
            except (OSError, ValueError):
                pass
        has_remote_url = bool(str(getattr(item, "url", "") or "").strip())
        metadata: dict[str, Any] = {
            "name": name,
            "extension": extension,
            "contentType": content_type,
            "hasLocalFile": has_local_file,
            "hasRemoteReference": has_remote_url,
        }
        if size_bytes is not None:
            metadata["sizeBytes"] = size_bytes
        result.append(metadata)
    return result


def configured_entry_filter(event: Any, config: Any = None) -> bool:
    """Check whether the configured Moyin natural-language entry may run.

    This function is intentionally side-effect free except for recording the
    top-level voice marker. It must be combined with AstrBot's real message
    type and adapter filters when decorating a handler.

    Args:
        event: AstrBot message event during waking-check processing.
        config: AstrBot global configuration, used for wake-prefix policy.

    Returns:
        ``True`` only for the configured platform/adapter and private chat. An
        explicit Moyin command is allowed even when a friend-message wake
        prefix is required; natural-language text follows that policy.
    """
    instance = _configured_instance
    if instance is None:
        return False
    if _get_config_value(getattr(instance, "config", None), "nl_routing_mode", "enabled") == "off":
        return False
    platform, adapter_id = _target(instance, config)
    get_platform = getattr(event, "get_platform_name", None)
    get_adapter = getattr(event, "get_platform_id", None)
    if not callable(get_platform) or not callable(get_adapter):
        return False
    if platform and str(get_platform()) != platform:
        return False
    if adapter_id and str(get_adapter()) != adapter_id:
        return False
    if not _is_private(event):
        return False

    mark_voice_input(event)
    text = extract_user_text(event)
    if is_explicit_moyin_command(text) or is_explicit_moyin_command(
        str(getattr(event, "message_str", "") or "")
    ):
        return False
    if _needs_wake_prefix(config):
        return bool(
            getattr(event, "is_at_or_wake_command", False)
        )
    # In AstrBot's default private-chat mode WakingCheckStage sets is_wake. A
    # direct private event without that flag is accepted for simple adapters.
    return True


class ConfiguredEntryFilter(CustomFilter):
    """AstrBot custom-filter adapter for the configured entry predicate."""

    def filter(self, event: Any, cfg: Any) -> bool:
        """Apply :func:`configured_entry_filter` to an AstrBot event.

        Args:
            event: Event currently being evaluated by WakingCheckStage.
            cfg: AstrBot global configuration.

        Returns:
            Whether the event may reach the Moyin natural-language handler.
        """
        return configured_entry_filter(event, cfg)


class ConfiguredArchiveFilter(CustomFilter):
    """Observe before STT without changing the configured wake policy."""

    def filter(self, event: Any, cfg: Any) -> bool:
        observer = getattr(_configured_instance, "sequence_observer", None)
        if observer is None or not observer.matches(event):
            return False
        observer.before_preprocess(event)
        # The archive cannot turn a sleeping private message into a model
        # request. Explicit commands retain their existing command wake path.
        return bool(getattr(event, "is_wake", False) or is_explicit_moyin_command(extract_user_text(event)))


class ConfiguredPublicFilter(CustomFilter):
    """Allow only public help questions on the configured group adapter."""

    def filter(self, event: Any, cfg: Any) -> bool:
        instance = _configured_instance
        if instance is None or _is_private(event):
            return False
        platform, adapter_id = _target(instance, cfg)
        if event.get_platform_name() != platform or (adapter_id and event.get_platform_id() != adapter_id):
            return False
        documents = getattr(instance, "group_documents", None)
        if documents is not None and documents.matches(event, instance.config):
            if documents.wants_cli(event, instance.config, extract_user_text(event)):
                return False
            raw = getattr(event.message_obj, "raw_message", None)
            if any(isinstance(item, File) for item in event.get_messages()) or (
                isinstance(raw, dict) and raw.get("wecom_file_errors")
            ):
                return False
        text = extract_user_text(event)
        return bool(re.search(r"(?:墨印|魔印|moyin).{0,16}(?:是什么|怎么|如何|能做什么|帮助|指令)|你记得我什么", text, re.I))


class ConfiguredDocumentFilter(CustomFilter):
    """Admit group files without opening any private student command route."""

    def filter(self, event: Any, cfg: Any) -> bool:
        instance = _configured_instance
        documents = getattr(instance, "group_documents", None)
        if documents is None or not documents.matches(event, instance.config):
            return False
        if is_explicit_moyin_command(extract_user_text(event)):
            return False
        if documents.wants_cli(event, instance.config, extract_user_text(event)):
            return True
        raw = getattr(event.message_obj, "raw_message", None)
        return any(isinstance(item, File) for item in event.get_messages()) or bool(
            isinstance(raw, dict) and raw.get("wecom_file_errors")
        )


class ConfiguredGroupDraftFilter(CustomFilter):
    """Keep explicit group mutations separate from document Q&A and private identity."""

    def filter(self, event: Any, cfg: Any) -> bool:
        from .group_drafts import is_draft_request

        instance = _configured_instance
        documents = getattr(instance, "group_documents", None)
        return bool(documents is not None and documents.matches(event, instance.config)
                    and getattr(event, "is_at_or_wake_command", False)
                    and is_draft_request(extract_user_text(event)))


__all__ = [
    "configure",
    "ConfiguredEntryFilter",
    "ConfiguredDocumentFilter",
    "ConfiguredGroupDraftFilter",
    "configured_entry_filter",
    "extract_user_text",
    "extract_file_context",
    "is_explicit_moyin_command",
    "mark_voice_input",
    "was_voice_input",
]
