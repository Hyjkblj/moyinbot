"""Backend-only template authoring checks and private student display reads."""
import asyncio
import sqlite3

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field

from app.core.extension_state import StateUnavailable
from app.repositories import content_template_jobs as jobs
from app.repositories.flow_roster import RosterAccessError
from app.services.content_template_engine import TemplateValidationError, preview
from app.services.security import get_current_flow_actor
from app.api.routes.student_flows import get_workflow_receiver, is_unified_receiver


class PrivateRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()
        async def wrapped(request):
            if request.headers.get("x-flow-preview-token"):
                return JSONResponse({"detail": "真实学生内容不向教师预览开放"}, status_code=403, headers={"Cache-Control": "private, no-store"})
            try:
                result = await handler(request)
            except HTTPException as error:
                return JSONResponse({"detail": error.detail}, status_code=error.status_code, headers={"Cache-Control": "private, no-store"})
            result.headers["Cache-Control"] = "private, no-store"
            return result
        return wrapped


teacher_router = APIRouter()
student_router = APIRouter(route_class=PrivateRoute)


class CheckRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: str = Field(max_length=32768)
    values: dict = Field(default_factory=dict, max_length=50)


@teacher_router.post("/content-templates/preview")
async def teacher_preview(payload: CheckRequest, response: Response, user=Depends(get_current_flow_actor)):
    response.headers["Cache-Control"] = "private, no-store"
    try:
        return await asyncio.to_thread(preview, payload.source, payload.values)
    except TemplateValidationError as error:
        return {"valid": False, "issues": [{"code": "template_invalid", "message": str(error), "line": error.line, "column": error.column}]}
    except ValueError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error


@student_router.get("/flow-instances/{instance_id}/content")
def student_content(instance_id: str, target: str = "_flow", retry: bool = False, student=Depends(get_workflow_receiver)):
    if len(target) > 256:
        raise HTTPException(status_code=422, detail="节点标识无效")
    try:
        if is_unified_receiver(student):
            return jobs.read_receiver_content(
                instance_id, str(student["userId"]), str(student["userGeneration"]), target, retry=retry,
            )
        return jobs.read_content(instance_id, int(student["id"]), target, retry=retry)
    except (KeyError, PermissionError, RosterAccessError) as error:
        raise HTTPException(status_code=404, detail="内容不存在或无权查看") from error
    except (ValueError, StateUnavailable, sqlite3.DatabaseError) as error:
        raise HTTPException(status_code=503, detail="个性化内容暂不可用") from error
