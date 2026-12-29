"""Real-session web assistance, independent from AstrBot."""
import asyncio
import logging

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

from app.core.extension_state import StateConflict, StateUnavailable
from app.domain.assistant_chat import AssistRequest, HistoryMessage, StuBuddyControl
from app.repositories.assistant_context import (
    AssistantContextConflict,
    AssistantQueryUnavailable,
    teacher_flow_list,
    teacher_summary,
)
from app.repositories.personal_filling import FillingAccessDenied, FillingTargetUnavailable
from app.repositories import stubuddy
from app.services import assistant_chat, assistant_llm, student_memory_chat, stubuddy_chat
from app.services.security import get_current_student, get_current_teacher
from app.core.config import settings

logger = logging.getLogger(__name__)


class PrivateAssistantRoute(APIRoute):
    """No-store also on validation/auth failures; bound body before JSON parsing."""
    def get_route_handler(self):
        original = super().get_route_handler()

        async def handler(request: Request):
            try:
                if request.method == "POST":
                    if request.headers.get("sec-fetch-site") == "cross-site":
                        raise HTTPException(403, "请从墨印页面发起请求")
                    if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
                        raise HTTPException(415, "请使用 JSON 请求")
                    content = bytearray()
                    async for chunk in request.stream():
                        content.extend(chunk)
                        if len(content) > 131072:
                            raise HTTPException(413, "Chat 请求过长，请缩短后重试")
                    request._body = bytes(content)
                result = await original(request)
                result.headers["Cache-Control"] = "no-store"
                return result
            except RequestValidationError:
                return JSONResponse(status_code=422, content={"detail": "请求参数无效，请检查当前任务与问题长度"},
                                    headers={"Cache-Control": "no-store"})
            except HTTPException as exc:
                return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail},
                                    headers={**(exc.headers or {}), "Cache-Control": "no-store"})
            except FillingAccessDenied:
                return JSONResponse(status_code=403, content={"detail": "用户身份已失效，请重新登录"},
                                    headers={"Cache-Control": "no-store"})
            except KeyError:
                return JSONResponse(status_code=404, content={"detail": "当前任务不存在或无权访问"},
                                    headers={"Cache-Control": "no-store"})
            except (AssistantContextConflict, FillingTargetUnavailable, StateConflict):
                return JSONResponse(status_code=409, content={"detail": "当前任务或参考已变化，请刷新任务后重新提问"},
                                    headers={"Cache-Control": "no-store"})
            except (AssistantQueryUnavailable, StateUnavailable, TimeoutError):
                return JSONResponse(status_code=503, content={"detail": "任务上下文暂不可用，仍可在原页面办理"},
                                    headers={"Cache-Control": "no-store"})
            except Exception:  # noqa: BLE001 -- Private HTTP boundary must not expose upstream data.
                # Do not serialize provider exceptions, paths or validation input.
                return JSONResponse(status_code=503, content={"detail": "工作助手暂不可用，仍可在原页面办理"},
                                    headers={"Cache-Control": "no-store"})
        return handler


router = APIRouter(route_class=PrivateAssistantRoute)
teacher_router = APIRouter(route_class=PrivateAssistantRoute)


def _identity(request: Request, audience: str):
    if "x-flow-preview-token" in request.headers:
        raise HTTPException(403, "预览不提供 Chat 私人上下文")
    unified_token = request.cookies.get("moyin_user_session")
    if unified_token and settings.unified_identity_read:
        from app.services.user_identity import get_current_user_session

        return get_current_user_session(unified_token)
    if audience == "student":
        return get_current_student(request.cookies.get("oa_session"))
    return get_current_teacher(request.cookies.get("teacher_session"))


def _account_id(identity: dict) -> int:
    return int(identity.get("accountId", identity.get("id")))


def _canonical_scope(identity):
    return {"user_id": identity["userId"], "user_generation": identity["userGeneration"]} if identity.get("userId") else {}


async def _with_disconnect(request: Request, coroutine):
    task = asyncio.create_task(coroutine)
    try:
        while not task.done():
            done, _ = await asyncio.wait({task}, timeout=0.2)
            if not done and await request.is_disconnected():
                raise asyncio.CancelledError()
        return await task
    finally:
        if not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass


@router.post("/assist")
async def ai_assist(payload: AssistRequest, request: Request):
    identity = await asyncio.to_thread(_identity, request, payload.audience)
    effective_audience = payload.audience
    if (not identity.get("userId") and payload.context.kind != "general"
            and ((payload.context.kind == "student_node") != (payload.audience == "student"))):
        raise HTTPException(403, "当前凭据无权访问该任务上下文")
    stu = payload.conversationId is not None
    if stu and not identity.get("userId") and effective_audience != "student":
        raise HTTPException(409, "当前会话缺少统一用户主体，请重新登录")
    llm_configured = assistant_llm.configured()
    if not stu and not llm_configured:
        raise HTTPException(503, "Chat 尚未配置或暂时关闭，请继续使用通知和原业务页面")
    context = payload.context.model_dump(exclude_none=True)
    account_id = int(identity.get("accountId", identity.get("id")))
    user_id = identity.get("userId")
    user_generation = identity.get("userGeneration")
    user_scope = {"user_id": user_id, "user_generation": user_generation} if user_id else {}
    history = [item.model_dump() for item in payload.history]
    lease = None
    stu_subject = None
    completed = False
    personalization_allowed = (await asyncio.to_thread(stubuddy.personalization_allowed, account_id, **user_scope)
                               if user_id or effective_audience == "student" else False)
    cross_channel = []
    try:
        with assistant_chat.limits.reserve(
            effective_audience, account_id, user_id=user_id, user_generation=user_generation,
        ):
            if stu:
                started = await asyncio.to_thread(
                    stubuddy.begin_turn, account_id, payload.conversationId, payload.conversationRevision,
                    payload.requestId, payload.message, context, payload.selectedText, **user_scope)
                if "replay" in started:
                    restored = await stubuddy_chat.read(account_id, expected_subject=started["subjectKey"], **user_scope)
                    latest = restored["turns"][-1:]
                    if (restored["conversationId"] != payload.conversationId or not latest
                            or latest[0]["reply"]["requestId"] != payload.requestId):
                        raise StateConflict("StuBuddy 对话已更新，请重新读取")
                    return {**latest[0]["reply"], "conversationRevision": restored["revision"]}
                lease = started["lease"]
                stu_subject = started["subjectKey"]
                personalization_allowed = started["personalizationAllowed"]
                history = started["history"]
                payload = payload.model_copy(update={"history": [HistoryMessage(**item) for item in history]})
                if started["continuationBefore"]:
                    cross_channel = await asyncio.to_thread(
                        stubuddy.continuation_context, account_id, "web", stu_subject,
                        before=started["continuationBefore"], **user_scope)
            query_history = [{"role": "user", "content": item["text"]} for item in cross_channel] + history
            snapshot = await asyncio.to_thread(assistant_chat.prepare, context, effective_audience, account_id,
                                               payload.message, query_history, user_id=user_id,
                                               user_generation=user_generation)
            if cross_channel:
                snapshot["crossChannelContext"] = [item["text"] for item in cross_channel]
            if payload.contextKey and payload.contextKey != snapshot["contextKey"]:
                raise AssistantContextConflict("任务版本已变化")
            memory = None
            if "workspaceAnswer" in snapshot:
                generated = None
            elif not llm_configured:
                if payload.context.kind == "general":
                    raise HTTPException(503, "StuBuddy 模型暂不可用，请稍后重试")
                generated = None
            elif personalization_allowed and (user_id or effective_audience == "student"):
                generated, memory = await _with_disconnect(
                    request, student_memory_chat.generate_reply(account_id, payload, snapshot, **user_scope))
            else:
                generated = await _with_disconnect(request, assistant_chat.generate(payload, snapshot))
            current_identity = await asyncio.to_thread(_identity, request, effective_audience)
            if (_account_id(current_identity) != account_id
                    or current_identity.get("userId") != user_id
                    or current_identity.get("userGeneration") != user_generation):
                raise AssistantContextConflict("账号已变化")
            current = await asyncio.to_thread(assistant_chat.prepare, context, effective_audience, account_id,
                                              payload.message, query_history, user_id=user_id,
                                              user_generation=user_generation)
            if current["verificationKey"] != snapshot["verificationKey"]:
                raise AssistantContextConflict("任务或来源已变化")
            if memory is not None:
                await memory.verify()
            reply = assistant_chat.response(payload, snapshot, generated, memory=memory)
            if effective_audience == "student" or stu:
                fingerprints = memory.fingerprints() if memory else {}
                reply = stubuddy_chat.public_reply(
                    reply, personal=bool(fingerprints), task=payload.context.kind != "general")
            if stu:
                saved = await asyncio.to_thread(
                    stubuddy.finish_turn, account_id, stu_subject, payload.conversationId,
                    payload.conversationRevision, lease, reply, current["verificationKey"],
                    fingerprints, cross_channel, **user_scope)
                completed = True
                return saved
            return reply
    finally:
        if stu and lease and not completed and stu_subject:
            try:
                await asyncio.to_thread(stubuddy.cancel_turn, account_id, stu_subject, payload.conversationId, lease, **user_scope)
            except (StateConflict, StateUnavailable, ValueError, KeyError):
                logger.info("StuBuddy lease cleanup deferred to expiration")


@router.get("/assist/conversation")
async def stu_buddy_conversation(request: Request):
    identity = await asyncio.to_thread(_identity, request, "student")
    return await stubuddy_chat.read(_account_id(identity), **_canonical_scope(identity))


@router.post("/assist/conversation/control")
async def stu_buddy_control(payload: StuBuddyControl, request: Request):
    identity = await asyncio.to_thread(_identity, request, "student")
    try:
        subject = await asyncio.to_thread(
            stubuddy.reset_conversation, _account_id(identity), payload.conversationId, payload.revision,
            payload.action, payload.captureEnabled, payload.continuationEnabled, **_canonical_scope(identity))
        return await stubuddy_chat.read(_account_id(identity), expected_subject=subject, **_canonical_scope(identity))
    except StateConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 -- keep private state details in server logs.
        logger.exception("StuBuddy conversation control failed")
        raise HTTPException(status_code=503, detail="续聊设置暂时无法更新，请稍后重试") from exc


@teacher_router.get("/versions/{version_id}/assistant-summary")
async def assistant_summary(version_id: str, request: Request,
                            nodeKey: str | None = Query(default=None, max_length=160)):
    if len(version_id) > 160 or not version_id:
        raise HTTPException(422, "版本标识无效")
    teacher = await asyncio.to_thread(_identity, request, "teacher")
    return await asyncio.to_thread(teacher_summary, version_id, teacher if teacher.get("userId") else _account_id(teacher), nodeKey)


@teacher_router.get("/assistant-flows")
async def assistant_flows(request: Request, offset: int = Query(default=0, ge=0, le=10000),
                          limit: int = Query(default=20, ge=1, le=50)):
    teacher = await asyncio.to_thread(_identity, request, "teacher")
    return await asyncio.to_thread(teacher_flow_list, teacher if teacher.get("userId") else _account_id(teacher), offset, limit)
