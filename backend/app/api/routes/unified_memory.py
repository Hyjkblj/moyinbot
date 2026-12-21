from hashlib import sha256
from typing import Annotated

from fastapi import APIRouter, Cookie, Depends, Header, Path, Query

from app.api.routes.private_tasks import Digest, PrivateTaskRoute
from app.domain.task_access import TaskError
from app.repositories import unified_memory_owner, unified_memory_timeline
from app.services.user_identity import get_current_user_session

router = APIRouter(prefix="/me/memory", route_class=PrivateTaskRoute)


def _memory_user(
    moyin_user_session: str | None = Cookie(default=None),
    expected_generation: str | None = Header(default=None, alias="X-Moyin-User-Generation", max_length=80),
):
    session = get_current_user_session(moyin_user_session)
    if expected_generation is not None and expected_generation != session["userGeneration"]:
        raise TaskError(409, "ACCOUNT_SELECTION_CHANGED", "当前账号已切换，请重新打开我的记忆")
    return {**session, "sessionHash": sha256(moyin_user_session.encode()).hexdigest()}


User = Annotated[dict, Depends(_memory_user)]
InstanceId = Annotated[str, Path(pattern=r"^[A-Za-z0-9_-]{1,128}$")]


@router.get("/timeline")
def read_timeline(
    user: User, cursor: str | None = Query(default=None, max_length=1536),
    session_ref: str | None = Query(default=None, alias="sessionRef", pattern=r"^activity-[a-f0-9]{64}$"),
    limit: int = Query(default=20, ge=1, le=100),
):
    return unified_memory_timeline.list_activity(user, cursor, session_ref, limit)


@router.get("/events/{event_id}/source")
def read_event_source(event_id: Digest, user: User):
    return unified_memory_timeline.read_source(user, event_id)


@router.get("/legacy-sessions")
def list_legacy_sessions(
    user: User, before: str | None = Query(default=None, pattern=r"^[A-Za-z0-9_-]{1,128}$"),
    limit: int = Query(default=20, ge=1, le=100),
):
    with unified_memory_timeline.memory_errors():
        return unified_memory_owner.legacy_sessions(user["sessionHash"], user["userId"], user["userGeneration"], before, limit)


@router.get("/legacy-sessions/{instance_id}")
def read_legacy_session(instance_id: InstanceId, user: User):
    with unified_memory_timeline.memory_errors():
        return unified_memory_owner.legacy_session(user["sessionHash"], user["userId"], user["userGeneration"], instance_id)
