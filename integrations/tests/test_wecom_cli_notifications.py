from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import sys
import time
from pathlib import Path

import pytest

from integrations.astrbot_plugin_moyin.notification_errors import (
    NotificationDeliveryError,
)
from integrations.astrbot_plugin_moyin.wecom_cli import WecomCliSender, WecomCliSettings
from integrations.astrbot_plugin_moyin.wecom_pairing import WecomPairingStore

SNAPSHOT = {"binding_id": "binding-1", "bound_at": "2026-11-11T01:00:00+00:00"}


def pairing(tmp_path: Path) -> WecomPairingStore:
    return WecomPairingStore(
        tmp_path / "pairings.db",
        channel_id="wecom-main-01",
        adapter_id="Moyin1qx",
        bot_id="bot-1",
    )


def test_direct_confirmation_fences_concurrent_changes_and_cancels_challenges(tmp_path):
    store = pairing(tmp_path)
    challenge = store.issue("chat-a", "1")
    store.confirm("user-1", "1", "chat-a", **SNAPSHOT, confirmed_by="teacher:1:00001", expected=None)
    current = store.snapshot("1")
    assert current["confirmed_by"] == "teacher:1:00001"
    assert store.resolve("user-1", "1", **SNAPSHOT) == "chat-a"
    with pytest.raises(ValueError, match="无效或已过期"):
        store.consume("user-1", "1", challenge, **SNAPSHOT)
    with pytest.raises(ValueError, match="其他操作"):
        store.confirm("user-1", "1", "chat-a", **SNAPSHOT, confirmed_by="teacher:2:00002", expected=None)
    with pytest.raises(ValueError, match="其他身份"):
        store.confirm("user-2", "2", "chat-a", **SNAPSHOT, confirmed_by="teacher:1:00001", expected=None)
    with pytest.raises(ValueError, match="其他身份"):
        store.confirm("user-2", "1", "chat-b", **SNAPSHOT, confirmed_by="teacher:1:00001", expected=current)
    store.confirm("user-1", "1", "chat-a", **SNAPSHOT, confirmed_by="teacher:1:00001", expected=current)
    assert store.snapshot("1") == current
    renewed = store.issue("chat-a", "1")
    store.revoke("user-1")
    with pytest.raises(ValueError, match="无效或已过期"):
        store.consume("user-1", "1", renewed, **SNAPSHOT)


def test_legacy_pairing_upgrade_preserves_but_rejects_unverified_snapshot(tmp_path):
    import hashlib
    scope = hashlib.sha256("\0".join(("wecom-main-01", "Moyin1qx", "bot-1")).encode()).hexdigest()
    with sqlite3.connect(tmp_path / "pairings.db") as db:
        db.execute("CREATE TABLE pairings(scope TEXT, user_id TEXT, chat_id TEXT, account_id TEXT, "
                   "PRIMARY KEY(scope,user_id), UNIQUE(scope,chat_id))")
        db.execute("INSERT INTO pairings VALUES (?,?,?,?)", (scope, "user-1", "chat-a", "1"))
    store = pairing(tmp_path)
    with pytest.raises(NotificationDeliveryError, match="尚未核实"):
        store.resolve("user-1", "1", **SNAPSHOT)
    store.confirm("user-1", "1", "chat-a", **SNAPSHOT, confirmed_by="teacher:1:00001", expected=store.snapshot("1"))
    with pytest.raises(NotificationDeliveryError, match="绑定已变更"):
        store.resolve("user-1", "1", binding_id="binding-1", bound_at="new-binding-time")
    assert store.resolve("user-1", "1", **SNAPSHOT) == "chat-a"


@pytest.mark.parametrize("rows", [[], [{"channel": "wecom_ai_bot", "enabled": False}],
    [{"channel": "wecom_ai_bot", "enabled": True, "optOutAt": "now", "maxPerDay": 3}],
    [{"channel": "wecom_ai_bot", "enabled": True, "maxPerDay": 0}],
    [{"channel": "wecom_ai_bot", "enabled": True, "maxPerDay": 3, "quietStart": "00:00", "quietEnd": "00:00"}],
])
def test_cli_explicit_subscription_and_quiet_time_fail_closed(rows):
    from integrations.astrbot_plugin_moyin.wecom_cli import require_notification_opt_in
    with pytest.raises(NotificationDeliveryError):
        require_notification_opt_in(rows, "wecom_ai_bot")


def test_pairing_is_account_bound_one_use_and_conflict_safe(tmp_path: Path):
    store = pairing(tmp_path)
    code = store.issue("chat-a", "student-1")
    store.consume("wecom-user-1", "student-1", code, **SNAPSHOT)
    assert store.resolve("wecom-user-1", "student-1", **SNAPSHOT) == "chat-a"
    with pytest.raises(ValueError, match="无效或已过期"):
        store.consume("wecom-user-1", "student-1", code, **SNAPSHOT)

    other = store.issue("chat-b", "student-2")
    with pytest.raises(ValueError, match="不是发给当前学生"):
        store.consume("wecom-user-2", "student-1", other, **SNAPSHOT)
    store.consume("wecom-user-2", "student-2", other, **SNAPSHOT)
    with pytest.raises(ValueError, match="其他身份"):
        code_again = store.issue("chat-a", "student-3")
        store.consume("wecom-user-3", "student-3", code_again, **SNAPSHOT)


def test_pairing_expiry_and_scope_isolation(tmp_path: Path, monkeypatch):
    store = pairing(tmp_path)
    code = store.issue("chat-a", "student-1")
    future = time.time() + 601
    monkeypatch.setattr(time, "time", lambda: future)
    with pytest.raises(ValueError, match="无效或已过期"):
        store.consume("wecom-user-1", "student-1", code, **SNAPSHOT)

    other = WecomPairingStore(
        store.path,
        channel_id="different-channel",
        adapter_id="Moyin1qx",
        bot_id="bot-1",
    )
    other_code = other.issue("chat-a", "student-1")
    with pytest.raises(ValueError, match="无效或已过期"):
        store.consume("wecom-user-2", "student-1", other_code, **SNAPSHOT)


def test_pairing_reissue_revoke_and_account_change(tmp_path: Path):
    store = pairing(tmp_path)
    first = store.issue("chat-a", "student-1")
    replacement = store.issue("chat-a", "student-1")
    with pytest.raises(ValueError):
        store.consume("user-1", "student-1", first, **SNAPSHOT)
    store.consume("user-1", "student-1", replacement, **SNAPSHOT)
    assert store.is_paired("chat-a", "student-1")
    with pytest.raises(NotificationDeliveryError):
        store.resolve("user-1", "student-2", **SNAPSHOT)
    store.revoke("user-1")
    with pytest.raises(NotificationDeliveryError):
        store.resolve("user-1", "student-1", **SNAPSHOT)
    code = store.issue("chat-a", "student-1")
    store.revoke_chat("chat-a")
    with pytest.raises(ValueError):
        store.consume("user-1", "student-1", code, **SNAPSHOT)


@pytest.mark.skipif(os.name == "nt", reason="Windows permissions use ACLs, not POSIX mode bits")
def test_pairing_database_permissions_are_private(tmp_path: Path):
    store = pairing(tmp_path)
    assert oct(store.path.stat().st_mode & 0o777) == "0o600"
    assert oct(store.path.parent.stat().st_mode & 0o777) == "0o700"


class FakeCliSender(WecomCliSender):
    def __init__(self, pairings: WecomPairingStore):
        super().__init__(
            WecomCliSettings(
                executable="C:/wecom-cli.exe",
                config_dir="C:/wecom-config",
                bot_id="bot-1",
            ),
            pairings,
        )
        self.calls: list[tuple[str, ...]] = []

    async def _run(self, *args: str, json_output: bool = True):
        self.calls.append(args)
        if args == ("--version",):
            return "wecom-cli 1.3.4 (linux x64)"
        if args == ("auth", "show"):
            return "Status: authorized\nBot ID: bot-1\n"
        if args == ("message", "aibot", "sessions", "list"):
            return {
                "sessions": [
                    {"chat_id": "chat-a", "chat_name": "学生A", "chat_type": "single"},
                    {"chat_id": "group-a", "chat_name": "班级群", "chat_type": "group"},
                ]
            }
        if args == ("schema", "get", "message.aibot.send"):
            return {"name": "message.aibot.send"}
        if args[:4] == ("message", "aibot", "send", "--json"):
            return {"ok": True}
        raise AssertionError(args)


class FakeMoyinOperatorClient:
    def __init__(self, name: str = "学生A"):
        self.name = name

    async def operator_student(self, account_id: int | str):
        return {
            "accountId": int(account_id),
            "studentNo": "20260001",
            "name": self.name,
        }

    async def close(self):
        return None


@pytest.mark.asyncio
async def test_cli_revocation_during_session_discovery_prevents_external_send(tmp_path):
    store = pairing(tmp_path)
    store.confirm("user-1", "1", "chat-a", **SNAPSHOT, confirmed_by="teacher:1:00001", expected=None)
    sender = FakeCliSender(store)
    original = sender._run

    async def run(*args, **kwargs):
        result = await original(*args, **kwargs)
        if args == ("message", "aibot", "sessions", "list"):
            store.revoke("user-1")
        return result

    sender._run = run
    with pytest.raises(NotificationDeliveryError):
        await sender.send("user-1", "reminder", account_id="1", **SNAPSHOT)
    assert not any(call[:4] == ("message", "aibot", "send", "--json") for call in sender.calls)


@pytest.mark.asyncio
async def test_teacher_secure_cookie_is_forwarded_only_to_fixed_loopback(monkeypatch):
    import httpx
    from deploy.wecom_cli_pair import TeacherSession

    seen = []
    def handler(request):
        seen.append(request)
        if request.url.path.endswith("/login"):
            return httpx.Response(200, json={"role": "super_admin"}, headers={"set-cookie": "teacher_session=test-session; Path=/; Secure; HttpOnly"})
        if request.url.path.endswith("/me"):
            assert request.headers["cookie"] == "teacher_session=test-session"
            return httpx.Response(200, json={"id": 1, "employeeNo": "00001", "role": "super_admin", "mustChangePassword": False})
        return httpx.Response(204)

    teacher = TeacherSession("http://127.0.0.1:8000")
    await teacher.client.aclose()
    teacher.client = httpx.AsyncClient(base_url="http://127.0.0.1:8000", transport=httpx.MockTransport(handler))
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    answers = iter(["测试教师", "00001"])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    monkeypatch.setattr("getpass.getpass", lambda _: "test-password")
    await teacher.login()
    await teacher.close()
    assert seen[-1].url.path == "/api/auth/teacher/logout"
    with pytest.raises(ValueError, match="HTTPS"):
        TeacherSession("http://example.org")


@pytest.mark.asyncio
@pytest.mark.parametrize("changed, evidence", [(False, "已通过独立可信联系人资料核验精确会话"), (True, "已通过独立可信联系人资料核验精确会话"), (False, "")])
async def test_direct_cli_is_send_free_and_rechecks_binding(tmp_path, monkeypatch, changed, evidence):
    from deploy import wecom_cli_pair as operator

    sender = FakeCliSender(pairing(tmp_path))
    binding = {"accountId": 1, "studentNo": "TEST-A", "name": "学生A", "platform": "wecom_ai_bot",
               "channelId": "channel", "userId": "user-1", "bindingId": SNAPSHOT["binding_id"], "boundAt": SNAPSHOT["bound_at"]}
    class Teacher:
        def __init__(self, _url):
            self.identity = {"id": 1, "employeeNo": "00001"}
            self.calls = 0
        async def login(self): pass
        async def check(self): pass
        async def close(self): pass
        async def binding(self, *_args):
            self.calls += 1
            return {**binding, "boundAt": "new-time"} if changed and self.calls > 1 else dict(binding)

    monkeypatch.setattr(operator, "TeacherSession", Teacher)
    answers = iter(["1", evidence, "yes"])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    args = operator.parser().parse_args(["pair-direct", "--account-id", "1"])
    if changed or not evidence:
        with pytest.raises(ValueError):
            await operator.teacher_operation(args, {"channel_id": "channel"}, sender)
        assert sender.pairings.snapshot("1") is None
    else:
        await operator.teacher_operation(args, {"channel_id": "channel"}, sender)
        assert sender.pairings.resolve("user-1", "1", **SNAPSHOT) == "chat-a"
    assert not any(call[:4] == ("message", "aibot", "send", "--json") for call in sender.calls)


def test_operation_log_failure_does_not_report_saved_mapping_as_failed(tmp_path, monkeypatch, capsys):
    from types import SimpleNamespace
    from deploy import wecom_cli_pair as operator
    sender = FakeCliSender(pairing(tmp_path))
    teacher = SimpleNamespace(identity={"id": 1, "employeeNo": "00001"})
    def unavailable(*_args, **_kwargs):
        raise OSError("disk unavailable")
    monkeypatch.setattr(operator.os, "open", unavailable)
    operator.log_operation(sender, teacher, "pair-direct", "1", result="confirmed")
    assert "不会回滚" in capsys.readouterr().err


@pytest.mark.asyncio
async def test_cli_sender_rechecks_single_session_and_sends_markdown(tmp_path: Path):
    store = pairing(tmp_path)
    code = store.issue("chat-a", "student-1")
    store.consume("wecom-user-1", "student-1", code, **SNAPSHOT)
    sender = FakeCliSender(store)
    assert await sender.send("wecom-user-1", "有新的作业", account_id="student-1", **SNAPSHOT) is True
    assert sender.calls.count(("message", "aibot", "sessions", "list")) == 1
    assert any(call[:4] == ("message", "aibot", "send", "--json") for call in sender.calls)


@pytest.mark.asyncio
async def test_cli_preflight_checks_schema_without_sending(tmp_path: Path):
    sender = FakeCliSender(pairing(tmp_path))
    await sender.preflight()
    assert ("schema", "get", "message.aibot.send") in sender.calls
    assert not any(call[:4] == ("message", "aibot", "send", "--json") for call in sender.calls)


@pytest.mark.asyncio
async def test_cli_sender_rejects_group_or_missing_session(tmp_path: Path):
    store = pairing(tmp_path)
    code = store.issue("group-a", "student-1")
    store.consume("wecom-user-1", "student-1", code, **SNAPSHOT)
    sender = FakeCliSender(store)
    with pytest.raises(NotificationDeliveryError, match="唯一单聊"):
        await sender.send("wecom-user-1", "提醒", account_id="student-1", **SNAPSHOT)


def test_cli_settings_reject_relative_secret_paths():
    with pytest.raises(ValueError, match="绝对路径"):
        WecomCliSettings.from_config(
            {
                "wecom_cli_path": "wecom-cli",
                "wecom_cli_config_dir": "relative",
                "wecom_cli_bot_id": "bot-1",
            }
        )


class FakeProcess:
    def __init__(self, output: bytes, *, returncode: int = 0, delay: float = 0):
        self.stdout = FakeStdout(output, delay)
        self.final_returncode = returncode
        self.returncode = None
        self.killed = False
        self.waited = False

    def kill(self):
        self.killed = True
        self.returncode = -9

    async def wait(self):
        self.waited = True
        if not self.killed:
            self.returncode = self.final_returncode
        return self.returncode


class FakeStdout:
    def __init__(self, output: bytes, delay: float):
        self.output = output
        self.delay = delay

    async def read(self, _size: int) -> bytes:
        if self.delay:
            await asyncio.sleep(self.delay)
        output, self.output = self.output, b""
        return output


@pytest.mark.asyncio
async def test_cli_subprocess_timeout_is_killed_and_waited(tmp_path: Path, monkeypatch):
    process = FakeProcess(b"{}", delay=2)

    async def spawn(*_args, **_kwargs):
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    settings = WecomCliSettings("C:/wecom-cli.exe", "C:/wecom-config", "bot-1", timeout=1)
    sender = WecomCliSender(settings, pairing(tmp_path))
    with pytest.raises(asyncio.TimeoutError):
        await sender._run("sessions")
    assert process.killed and process.waited


@pytest.mark.asyncio
async def test_cli_error_does_not_expose_raw_message(tmp_path: Path, monkeypatch):
    process = FakeProcess(
        json.dumps({"error": {"code": 893201, "message": "secret-user-token"}}).encode(),
        returncode=1,
    )

    async def spawn(*_args, **_kwargs):
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    sender = WecomCliSender(
        WecomCliSettings("C:/wecom-cli.exe", "C:/wecom-config", "bot-1"),
        pairing(tmp_path),
    )
    with pytest.raises(NotificationDeliveryError) as error:
        await sender._run("send")
    assert "893201" in str(error.value)
    assert "secret-user-token" not in str(error.value)
    assert error.value.retryable is False


@pytest.mark.asyncio
async def test_cli_large_output_is_killed_and_bounded(tmp_path: Path, monkeypatch):
    process = FakeProcess(b"x" * 1_048_577)

    async def spawn(*_args, **_kwargs):
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    sender = FakeCliSender(pairing(tmp_path))
    with pytest.raises(NotificationDeliveryError, match="输出超过限制"):
        await WecomCliSender._run(sender, "probe")
    assert process.killed and process.waited


def test_pair_operator_preserves_selected_chat_when_list_reorders(
    tmp_path: Path, monkeypatch
):
    from deploy import wecom_cli_pair as operator

    sender = FakeCliSender(pairing(tmp_path))
    original = sender._run
    count = 0

    async def run(*args, **kwargs):
        nonlocal count
        result = await original(*args, **kwargs)
        if args == ("message", "aibot", "sessions", "list"):
            count += 1
            result["sessions"].append(
                {"chat_id": "chat-b", "chat_name": "学生B", "chat_type": "single"}
            )
            if count > 1:
                result["sessions"].reverse()
        return result

    monkeypatch.setattr(sender, "_run", run)
    monkeypatch.setattr(operator, "load_config", lambda _: {})
    monkeypatch.setattr(operator, "build_sender", lambda *_: sender)
    monkeypatch.setattr(
        operator,
        "build_moyin_client",
        lambda _config: FakeMoyinOperatorClient("未匹配学生"),
    )
    monkeypatch.setattr(operator.sys.stdin, "isatty", lambda: True)
    answers = iter(["1", "yes"])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    args = operator.parser().parse_args(["pair", "--account-id", "1"])
    asyncio.run(operator.run(args))
    sent = [call for call in sender.calls if call[:4] == ("message", "aibot", "send", "--json")]
    assert json.loads(sent[0][4])["chat_id"] == "chat-a"


def test_pair_operator_preselects_unique_exact_name(tmp_path: Path, monkeypatch):
    from deploy import wecom_cli_pair as operator

    sender = FakeCliSender(pairing(tmp_path))
    monkeypatch.setattr(operator, "load_config", lambda _: {})
    monkeypatch.setattr(operator, "build_sender", lambda *_: sender)
    monkeypatch.setattr(
        operator,
        "build_moyin_client",
        lambda _config: FakeMoyinOperatorClient("学生A"),
    )
    args = operator.parser().parse_args(["pair", "--account-id", "1", "--yes"])
    asyncio.run(operator.run(args))
    sent = [
        call
        for call in sender.calls
        if call[:4] == ("message", "aibot", "send", "--json")
    ]
    assert json.loads(sent[0][4])["chat_id"] == "chat-a"


@pytest.mark.asyncio
async def test_real_cli_process_ignores_inherited_credentials(tmp_path: Path, monkeypatch):
    real_spawn = asyncio.create_subprocess_exec
    monkeypatch.setenv("WECOM_CLI_ACCESS_TOKEN", "must-not-be-inherited")
    script = (
        "import json,os; print(json.dumps({"
        "'tokenPresent':'WECOM_CLI_ACCESS_TOKEN' in os.environ,"
        "'config':os.environ.get('WECOM_CLI_CONFIG_DIR')}))"
    )

    async def spawn(_executable, *_args, **kwargs):
        return await real_spawn(sys.executable, "-c", script, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    sender = FakeCliSender(pairing(tmp_path))
    result = await WecomCliSender._run(sender, "probe")
    assert result == {"tokenPresent": False, "config": sender.settings.config_dir}


@pytest.mark.asyncio
async def test_real_cli_cancel_reaps_subprocess(tmp_path: Path, monkeypatch):
    real_spawn = asyncio.create_subprocess_exec
    spawned = asyncio.Event()
    processes = []

    async def spawn(_executable, *_args, **kwargs):
        process = await real_spawn(sys.executable, "-c", "import time; time.sleep(30)", **kwargs)
        processes.append(process)
        spawned.set()
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    sender = FakeCliSender(pairing(tmp_path))
    task = asyncio.create_task(WecomCliSender._run(sender, "probe"))
    await spawned.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert processes[0].returncode is not None
