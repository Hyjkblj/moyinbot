"""Current users can read only their own authorized private projections."""
import json
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

from app.api.routes.student_flows import get_private_workflow_receiver
from app.core.extension_state import StateConflict
from app.repositories.cognitive_sequence import subject_session, task_timeline
from app.repositories.learning_analysis import collect_learning_analysis
from app.repositories.sequence_sources import ingest_client_events
from app.repositories.student_assessment import (
    assessment_preference_projection,
    emotion_projection,
    set_assessment_preference,
    set_emotion_preference,
)
from app.repositories.student_insight_timeline import insights_timeline, submission_activity
from app.repositories.student_observations import behavior_metrics, task_performance
from app.services.local_semantic_model import release_status


class PrivateObservationRoute(APIRoute):
    """Keep private responses uncacheable, including dependency/validation errors."""
    def get_route_handler(self):
        original = super().get_route_handler()

        async def handler(request: Request):
            try:
                result = await original(request)
            except HTTPException as exc:
                return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail},
                                    headers={**(exc.headers or {}), "Cache-Control": "no-store"})
            except RequestValidationError:
                return JSONResponse(status_code=422, content={"detail": "个人观察请求参数无效"},
                                    headers={"Cache-Control": "no-store"})
            result.headers["Cache-Control"] = "no-store"
            return result
        return handler


router = APIRouter(route_class=PrivateObservationRoute)


def current_observation_user(request: Request, user: Annotated[dict, Depends(get_private_workflow_receiver)]):
    expected = request.headers.get("x-moyin-user-generation")
    if expected is not None and expected != user.get("userGeneration"):
        raise HTTPException(409, "当前账号已切换，请重新打开个人记录")
    return user


CurrentUser = Annotated[dict, Depends(current_observation_user)]
CaptureUser = Annotated[dict, Depends(get_private_workflow_receiver)]


@router.get("/observations")
def observations(request: Request, response: Response, student: CurrentUser):
    response.headers["Cache-Control"] = "no-store"
    if "x-flow-preview-token" in request.headers:
        raise HTTPException(403, "流程预览不提供个人观察", headers={"Cache-Control": "no-store"})
    account_id = student.get("id")
    identity = {"user_id": student.get("userId"), "user_generation": student.get("userGeneration")}
    preference = assessment_preference_projection(account_id, **identity)
    learning = collect_learning_analysis(account_id, **identity)["projection"] if preference["enabled"] else {
        "status": "disabled", "message": "开启个人学习评估后，可查看私人的学习表现分析。",
        "categories": [], "mastery": None, "practice": {}, "subsequentAttempts": {},
        "scoreSeries": [], "behaviorMetrics": []}
    model = release_status()
    task = task_performance(account_id, **identity)
    if preference["enabled"]:
        learning["behaviorMetrics"] = behavior_metrics(task)
        learning["behaviorScope"] = "current_visible_task_snapshot"
    emotion = emotion_projection(account_id, model["fingerprint"], model["status"] == "approved", **identity)
    # A concurrent opt-out invalidates this response as well as stored results.
    if assessment_preference_projection(account_id, **identity)["version"] != preference["version"]:
        raise HTTPException(409, "个人评估设置已变化，请刷新后查看")
    return {"taskPerformance": task,
        "assessmentPreference": preference,
        "emotionObservation": emotion,
        "learningAnalysis": learning,
        "personalTimeline": task_timeline(account_id, **identity)}


@router.put("/observations/preferences")
def update_assessment_preference(body: dict, response: Response, student: CurrentUser):
    response.headers["Cache-Control"] = "no-store"
    try:
        return set_assessment_preference(student.get("id"), body.get("enabled"),
                                         user_id=student.get("userId"), user_generation=student.get("userGeneration"))
    except ValueError as exc:
        raise HTTPException(422, "个人评估设置无效") from exc


@router.put("/observations/preferences/emotion")
def update_emotion_preference(body: dict, response: Response, student: CurrentUser):
    response.headers["Cache-Control"] = "no-store"
    model = release_status()
    if body.get("enabled") is True and model["status"] != "approved":
        raise HTTPException(409, "情绪观察模型仍在独立验证，暂不可开启")
    try:
        return set_emotion_preference(student.get("id"), body.get("enabled"),
                                      user_id=student.get("userId"), user_generation=student.get("userGeneration"))
    except ValueError as exc:
        raise HTTPException(422, "情绪观察设置无效") from exc


@router.get("/observations/timeline")
def timeline(response: Response, student: CurrentUser, cursor: str | None = Query(default=None, max_length=1000)):
    response.headers["Cache-Control"] = "no-store"
    try:
        before = json.loads(cursor) if cursor else None
        if before is not None and (not isinstance(before, list) or len(before) != 3
                or not isinstance(before[0], str) or not isinstance(before[1], int) or not isinstance(before[2], str)):
            raise ValueError()
        return task_timeline(student.get("id"), before, user_id=student.get("userId"),
                             user_generation=student.get("userGeneration"))
    except (ValueError, TypeError) as exc:
        raise HTTPException(422, "时间线分页参数无效") from exc


@router.get("/observations/activity")
def activity(request: Request, response: Response, student: CurrentUser,
             month: str | None = Query(default=None, max_length=7)):
    response.headers["Cache-Control"] = "no-store"
    if "x-flow-preview-token" in request.headers:
        raise HTTPException(403, "流程预览不提供个人活动", headers={"Cache-Control": "no-store"})
    try:
        return submission_activity(student.get("id"), month, **{
            "user_id": student.get("userId"), "user_generation": student.get("userGeneration")})
    except (ValueError, TypeError, OverflowError) as exc:
        raise HTTPException(422, "活动月份无效", headers={"Cache-Control": "no-store"}) from exc


@router.get("/observations/insights-timeline")
def business_timeline(request: Request, response: Response, student: CurrentUser,
                      month: str | None = Query(default=None, max_length=7),
                      date: str | None = Query(default=None, max_length=10),
                      kind: str | None = Query(default=None, max_length=20),
                      cursor: str | None = Query(default=None, max_length=1000)):
    response.headers["Cache-Control"] = "no-store"
    if "x-flow-preview-token" in request.headers:
        raise HTTPException(403, "流程预览不提供个人时间线", headers={"Cache-Control": "no-store"})
    try:
        return insights_timeline(student.get("id"), month=month, day=date, kind=kind,
                                 before=json.loads(cursor) if cursor else None,
                                 user_id=student.get("userId"), user_generation=student.get("userGeneration"))
    except (ValueError, TypeError, OverflowError) as exc:
        raise HTTPException(422, "时间线筛选或分页参数无效", headers={"Cache-Control": "no-store"}) from exc


@router.get("/sequence-session")
def sequence_session(response: Response, student: CaptureUser, instance_id: str = Query(min_length=1, max_length=100)):
    response.headers["Cache-Control"] = "no-store"
    try:
        return subject_session(student.get("id"), instance_id,
                               user_id=student.get("userId"), user_generation=student.get("userGeneration"))
    except ValueError as exc:
        raise HTTPException(403, "无权采集该正式流程") from exc


@router.post("/sequence-events")
async def client_events(request: Request, response: Response, student: CaptureUser):
    response.headers["Cache-Control"] = "no-store"
    raw = await request.body()
    if len(raw) > 1024 * 1024:
        raise HTTPException(413, "填写事件批次过大")
    try:
        body = json.loads(raw)
        return ingest_client_events(student.get("id"), body["subjectToken"], body["events"],
                                    user_id=student.get("userId"),
                                    user_generation=student.get("userGeneration"))
    except StateConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except (ValueError, TypeError, KeyError) as exc:
        raise HTTPException(422, "填写事件格式无效") from exc
