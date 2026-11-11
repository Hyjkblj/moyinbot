"""Only current student sessions can read the four safe presentation sections."""
import json

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response

from app.core.extension_state import StateConflict
from app.repositories.cognitive_sequence import subject_session, task_timeline
from app.repositories.sequence_sources import ingest_client_events
from app.repositories.student_observations import task_performance
from app.services.security import get_current_student

router = APIRouter()


@router.get("/observations")
def observations(response: Response, student: dict = Depends(get_current_student)):
    response.headers["Cache-Control"] = "no-store"
    return {"taskPerformance": task_performance(int(student["id"])),
        "emotionObservation": {"status": "not_available", "message": "尚未开放情绪观察，暂时无法判断。"},
        "learningAnalysis": {"status": "not_available", "message": "尚未开放学习表现分析，暂时无法判断。"},
        "personalTimeline": task_timeline(int(student["id"]))}


@router.get("/observations/timeline")
def timeline(response: Response, cursor: str | None = Query(default=None, max_length=1000), student: dict = Depends(get_current_student)):
    response.headers["Cache-Control"] = "no-store"
    try:
        before = json.loads(cursor) if cursor else None
        if before is not None and (not isinstance(before, list) or len(before) != 3
                or not isinstance(before[0], str) or not isinstance(before[1], int) or not isinstance(before[2], str)):
            raise ValueError()
        return task_timeline(int(student["id"]), before)
    except (ValueError, TypeError) as exc:
        raise HTTPException(422, "时间线分页参数无效") from exc


@router.get("/sequence-session")
def sequence_session(response: Response, instance_id: str = Query(min_length=1, max_length=100), student: dict = Depends(get_current_student)):
    response.headers["Cache-Control"] = "no-store"
    try:
        return subject_session(int(student["id"]), instance_id)
    except ValueError as exc:
        raise HTTPException(403, "流程实例不属于当前学生") from exc


@router.post("/sequence-events")
async def client_events(request: Request, response: Response, student: dict = Depends(get_current_student)):
    response.headers["Cache-Control"] = "no-store"
    raw = await request.body()
    if len(raw) > 1024 * 1024:
        raise HTTPException(413, "填写事件批次过大")
    try:
        body = json.loads(raw)
        return ingest_client_events(int(student["id"]), body["subjectToken"], body["events"])
    except StateConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except (ValueError, TypeError, KeyError) as exc:
        raise HTTPException(422, "填写事件格式无效") from exc
