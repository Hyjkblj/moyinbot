"""Real-session web assistance, independent from AstrBot."""
import asyncio

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

from app.core.extension_state import StateConflict, StateUnavailable
from app.domain.assistant_chat import AssistRequest
from app.repositories.assistant_context import (
    AssistantContextConflict,
    AssistantQueryUnavailable,
    teacher_flow_list,
    teacher_summary,
)
from app.repositories.personal_filling import FillingAccessDenied, FillingTargetUnavailable
from app.services import assistant_chat, assistant_llm, student_memory_chat
from app.services.security import get_current_student, get_current_teacher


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
                return JSONResponse(status_code=403, content={"detail": "学生身份已失效，请重新登录"},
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
        raise HTTPException(403, "教师学生预览不提供 Chat 私人上下文")
    if audience == "student":
        return get_current_student(request.cookies.get("oa_session"))
    return get_current_teacher(request.cookies.get("teacher_session"))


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
    if not assistant_llm.configured():
        raise HTTPException(503, "Chat 尚未配置或暂时关闭，请继续使用通知和原业务页面")
    context = payload.context.model_dump(exclude_none=True)
    account_id = int(identity["id"])
    history = [item.model_dump() for item in payload.history]
    with assistant_chat.limits.reserve(payload.audience, account_id):
        snapshot = await asyncio.to_thread(assistant_chat.prepare, context, payload.audience, account_id,
                                           payload.message, history)
        if payload.contextKey and payload.contextKey != snapshot["contextKey"]:
            raise AssistantContextConflict("任务版本已变化")
        memory = None
        if payload.audience == "student" and "workspaceAnswer" not in snapshot:
            generated, memory = await _with_disconnect(
                request, student_memory_chat.generate_reply(account_id, payload, snapshot))
        else:
            generated = await _with_disconnect(request, assistant_chat.generate(payload, snapshot))
        # Network calls hold no SQL/JSON locks. Re-auth and re-read before returning facts.
        current_identity = await asyncio.to_thread(_identity, request, payload.audience)
        if int(current_identity["id"]) != account_id:
            raise AssistantContextConflict("账号已变化")
        current = await asyncio.to_thread(assistant_chat.prepare, context, payload.audience, account_id,
                                          payload.message, history)
        if current["verificationKey"] != snapshot["verificationKey"]:
            raise AssistantContextConflict("任务或来源已变化")
        if memory is not None:
            await memory.verify()
        return assistant_chat.response(payload, snapshot, generated, memory=memory)


@teacher_router.get("/versions/{version_id}/assistant-summary")
async def assistant_summary(version_id: str, request: Request,
                            nodeKey: str | None = Query(default=None, max_length=160)):
    if len(version_id) > 160 or not version_id:
        raise HTTPException(422, "版本标识无效")
    teacher = await asyncio.to_thread(_identity, request, "teacher")
    return await asyncio.to_thread(teacher_summary, version_id, int(teacher["id"]), nodeKey)


@teacher_router.get("/assistant-flows")
async def assistant_flows(request: Request, offset: int = Query(default=0, ge=0, le=10000),
                          limit: int = Query(default=20, ge=1, le=50)):
    teacher = await asyncio.to_thread(_identity, request, "teacher")
    return await asyncio.to_thread(teacher_flow_list, int(teacher["id"]), offset, limit)
