"""本人记忆图谱只读接口。"""
from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Cookie, Depends, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

from app.core.config import settings
from app.repositories.memory_graph_projection import GraphProjectionError, read_graph_projection
from app.services.security import get_current_student
from app.services.user_identity import get_current_user_session


class NoStoreGraphRoute(APIRoute):
    def get_route_handler(self):
        original = super().get_route_handler()

        async def handler(request: Request):
            try:
                result = await original(request)
            except HTTPException as exc:
                return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail},
                                    headers={**(exc.headers or {}), "Cache-Control": "no-store"})
            except RequestValidationError:
                return JSONResponse(status_code=422, content={"detail": "记忆图谱请求参数无效"},
                                    headers={"Cache-Control": "no-store"})
            except Exception:
                import logging
                logging.getLogger(__name__).exception("student memory graph request failed")
                return JSONResponse(status_code=503, content={"detail": "记忆图谱暂时不可用，请稍后重试"},
                                    headers={"Cache-Control": "no-store", "Retry-After": "2"})
            result.headers["Cache-Control"] = "no-store"
            return result

        return handler


router = APIRouter(route_class=NoStoreGraphRoute)


def current_memory_user(moyin_user_session: str | None = Cookie(default=None),
                        oa_session: str | None = Cookie(default=None)):
    if moyin_user_session and settings.unified_identity_read:
        return get_current_user_session(moyin_user_session)
    return get_current_student(oa_session)


CurrentStudent = Annotated[dict, Depends(current_memory_user)]


def _read(student: dict, resource: str, response: Response, **kwargs):
    response.headers["Cache-Control"] = "no-store"
    try:
        if "subjectKey" in student:
            return read_graph_projection(None, resource, unified_session=student, **kwargs)
        return read_graph_projection(int(student["id"]), resource, **kwargs)
    except GraphProjectionError as exc:
        if exc.code == "resource_not_found":
            raise HTTPException(404, "图谱资源不存在") from exc
        if exc.code in {"snapshot_refresh_required", "stale_cursor"}:
            raise HTTPException(409, exc.code) from exc
        if exc.code == "snapshot_required":
            raise HTTPException(400, "需要图谱快照") from exc
        if exc.code == "memory_disabled":
            raise HTTPException(403, "个人记忆已关闭") from exc
        if exc.code == "session_required":
            raise HTTPException(exc.status, "请重新登录或完成账号设置") from exc
        raise HTTPException(exc.status, "记忆图谱请求无效") from exc


@router.get("/memory/graph")
def graph(response: Response, student: CurrentStudent, snapshot_id: str | None = Query(default=None, alias="snapshotId"),
          cursor: str | None = Query(default=None, max_length=4096), limit: int = Query(default=100, ge=1, le=200)):
    return _read(student, "overview", response, snapshot_id=snapshot_id, cursor=cursor, limit=limit)


@router.get("/memory/graph/bootstrap")
def graph_bootstrap(response: Response, student: CurrentStudent):
    response.headers["Cache-Control"] = "no-store"
    if "subjectKey" in student:
        return _read(student, "bootstrap", response)
    try:
        from app.repositories.memory_graph_projection import read_graph_bootstrap
        result = read_graph_bootstrap(int(student["id"]))
        if result.get("status") == "stale":
            from app.repositories.memory_graph_projection import queue_graph_projection_refresh
            queue_graph_projection_refresh(int(student["id"]))
        return JSONResponse(content=result, headers={"Cache-Control": "no-store"})
    except GraphProjectionError as exc:
        if exc.code in {"snapshot_refresh_required", "stale_cursor"}:
            raise HTTPException(409, exc.code) from exc
        if exc.code == "memory_disabled":
            raise HTTPException(403, "个人记忆已关闭") from exc
        raise HTTPException(exc.status, "记忆图谱请求无效") from exc


@router.get("/memory/sessions/{session_ref}/graph")
def session_graph(response: Response, student: CurrentStudent, session_ref: str,
                  snapshot_id: str = Query(alias="snapshotId"), cursor: str | None = Query(default=None, max_length=4096),
                  limit: int = Query(default=100, ge=1, le=200)):
    return _read(student, "session_graph", response, session_ref=session_ref, snapshot_id=snapshot_id,
                 cursor=cursor, limit=limit)


@router.get("/memory/sessions/{session_ref}")
def session(response: Response, student: CurrentStudent, session_ref: str,
            snapshot_id: str = Query(alias="snapshotId")):
    return _read(student, "session", response, session_ref=session_ref, snapshot_id=snapshot_id)


@router.get("/memory/activity")
def activity(response: Response, student: CurrentStudent, snapshot_id: str = Query(alias="snapshotId"),
             session_ref: str | None = Query(default=None, alias="sessionRef"),
             cursor: str | None = Query(default=None, max_length=4096), limit: int = Query(default=100, ge=1, le=200)):
    return _read(student, "activity", response, snapshot_id=snapshot_id, event_session_ref=session_ref,
                 cursor=cursor, limit=limit)


@router.get("/memory/entities/{entity_ref}")
def entity(response: Response, student: CurrentStudent, entity_ref: str, snapshot_id: str = Query(alias="snapshotId"),
           cursor: str | None = Query(default=None, max_length=4096),
           limit: int = Query(default=100, ge=1, le=200)):
    return _read(student, "entity", response, resource_ref=entity_ref, snapshot_id=snapshot_id,
                 cursor=cursor, limit=limit)


@router.get("/memory/candidates/{candidate_ref}")
def candidate(response: Response, student: CurrentStudent, candidate_ref: str, snapshot_id: str = Query(alias="snapshotId"),
              cursor: str | None = Query(default=None, max_length=4096),
              limit: int = Query(default=100, ge=1, le=200)):
    return _read(student, "candidate", response, resource_ref=candidate_ref, snapshot_id=snapshot_id,
                 cursor=cursor, limit=limit)


@router.get("/memory/entities/{entity_ref}/relations")
def entity_relations(response: Response, student: CurrentStudent, entity_ref: str, snapshot_id: str = Query(alias="snapshotId"),
                     cursor: str | None = Query(default=None, max_length=4096),
                     limit: int = Query(default=100, ge=1, le=200)):
    return _read(student, "entity_relations", response, resource_ref=entity_ref, snapshot_id=snapshot_id,
                 cursor=cursor, limit=limit)


@router.get("/memory/candidates/{candidate_ref}/relations")
def candidate_relations(response: Response, student: CurrentStudent, candidate_ref: str, snapshot_id: str = Query(alias="snapshotId"),
                        cursor: str | None = Query(default=None, max_length=4096),
                        limit: int = Query(default=100, ge=1, le=200)):
    return _read(student, "candidate_relations", response, resource_ref=candidate_ref, snapshot_id=snapshot_id,
                 cursor=cursor, limit=limit)


@router.get("/memory/relations/{relation_ref}")
def relation(response: Response, student: CurrentStudent, relation_ref: str, snapshot_id: str = Query(alias="snapshotId")):
    return _read(student, "relation", response, resource_ref=relation_ref, snapshot_id=snapshot_id)


@router.get("/memory/memories/{memory_ref}")
def memory(response: Response, student: CurrentStudent, memory_ref: str, snapshot_id: str = Query(alias="snapshotId"),
           cursor: str | None = Query(default=None, max_length=4096),
           limit: int = Query(default=100, ge=1, le=200)):
    return _read(student, "memory", response, resource_ref=memory_ref, snapshot_id=snapshot_id,
                 cursor=cursor, limit=limit)


@router.get("/memory/evidence/{evidence_ref}")
def evidence(response: Response, student: CurrentStudent, evidence_ref: str, snapshot_id: str = Query(alias="snapshotId")):
    return _read(student, "evidence", response, resource_ref=evidence_ref, snapshot_id=snapshot_id)
