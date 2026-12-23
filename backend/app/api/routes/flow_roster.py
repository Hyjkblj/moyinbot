from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field

from app.core.extension_state import StateConflict, StateUnavailable
from app.repositories.flow_roster import (
    add_roster_teachers,
    list_discoverable_flows,
    roster_visibility,
    search_roster_teachers,
    RosterValidationError,
    import_class_roster,
    import_roster,
    list_roster,
    list_roster_classes,
    revoke_roster_entries,
    revoke_roster_entry,
)
from app.services.security import get_current_flow_actor, flow_owner_id

router = APIRouter(dependencies=[Depends(get_current_flow_actor)])


class RosterEntryRequest(BaseModel):
    studentNo: str = Field(min_length=1, max_length=32)
    name: str = Field(min_length=1, max_length=64)


class ImportRosterRequest(BaseModel):
    entries: list[RosterEntryRequest] = Field(min_length=1, max_length=5000)
    sourceFileName: str = Field(min_length=1, max_length=255)


class ImportClassRosterRequest(BaseModel):
    classNames: list[str] = Field(min_length=1, max_length=100)


def _not_found() -> HTTPException:
    return HTTPException(status_code=404, detail="流程或名单记录不存在")


@router.get("/{flow_id}/roster")
def get_flow_roster(
    flow_id: str,
    teacher: dict[str, object] = Depends(get_current_flow_actor),
) -> dict[str, object]:
    try:
        return list_roster(flow_id, flow_owner_id(teacher))
    except KeyError as exc:
        raise _not_found() from exc


@router.post("/{flow_id}/roster/import")
def import_flow_roster(
    flow_id: str,
    payload: ImportRosterRequest,
    teacher: dict[str, object] = Depends(get_current_flow_actor),
) -> dict[str, object]:
    try:
        entries: list[dict[str, Any]] = [entry.model_dump() for entry in payload.entries]
        return import_roster(
            flow_id,
            flow_owner_id(teacher),
            entries,
            payload.sourceFileName,
        )
    except KeyError as exc:
        raise _not_found() from exc
    except RosterValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/{flow_id}/roster/classes")
def get_flow_roster_classes(
    flow_id: str, response: Response,
    teacher: dict[str, object] = Depends(get_current_flow_actor),
) -> dict[str, object]:
    response.headers["Cache-Control"] = "no-store"
    try:
        return list_roster_classes(flow_id, flow_owner_id(teacher))
    except KeyError as exc:
        raise _not_found() from exc


@router.post("/{flow_id}/roster/import-classes")
def import_flow_roster_classes(
    flow_id: str, payload: ImportClassRosterRequest,
    teacher: dict[str, object] = Depends(get_current_flow_actor),
) -> dict[str, object]:
    try:
        return import_class_roster(flow_id, flow_owner_id(teacher), payload.classNames)
    except KeyError as exc:
        raise _not_found() from exc
    except RosterValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.delete("/{flow_id}/roster/{entry_id}")
def delete_flow_roster_entry(
    flow_id: str,
    entry_id: int,
    teacher: dict[str, object] = Depends(get_current_flow_actor),
) -> dict[str, object]:
    try:
        return revoke_roster_entry(flow_id, entry_id, flow_owner_id(teacher))
    except KeyError as exc:
        raise _not_found() from exc


class RevokeRosterRequest(BaseModel):
    entryIds: list[int] = Field(min_length=1, max_length=5000)


@router.post("/{flow_id}/roster/revoke")
def revoke_flow_roster_entries(flow_id: str, payload: RevokeRosterRequest,
                              teacher: dict[str, object] = Depends(get_current_flow_actor)) -> dict[str, object]:
    try:
        return revoke_roster_entries(flow_id, payload.entryIds, flow_owner_id(teacher))
    except KeyError as exc:
        raise _not_found() from exc
    except RosterValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


class RosterTeachersRequest(BaseModel):
    teacherIds: list[int] = Field(min_length=1, max_length=100)


class RosterVisibilityRequest(BaseModel):
    visibility: Literal["private", "authenticated"]


@router.get("/discovery/published")
def discover_published_flows(
    response: Response,
    actor: dict = Depends(get_current_flow_actor),
    offset: int = Query(0, ge=0),
    limit: int = Query(30, ge=1, le=100),
):
    response.headers["Cache-Control"] = "no-store"
    rows = list_discoverable_flows(flow_owner_id(actor), offset, limit + 1)
    return {"items": rows[:limit], "nextOffset": offset + limit if len(rows) > limit else None}


@router.get("/{flow_id}/roster/teachers")
def find_roster_teachers(
    flow_id: str, response: Response, query: str = Query(min_length=1, max_length=64),
    actor: dict = Depends(get_current_flow_actor),
):
    response.headers["Cache-Control"] = "no-store"
    try:
        return {"items": search_roster_teachers(flow_id, flow_owner_id(actor), query.strip())}
    except KeyError as exc:
        raise _not_found() from exc


@router.post("/{flow_id}/roster/teachers")
def select_roster_teachers(
    flow_id: str, payload: RosterTeachersRequest, actor: dict = Depends(get_current_flow_actor),
):
    try:
        return add_roster_teachers(flow_id, flow_owner_id(actor), payload.teacherIds)
    except KeyError as exc:
        raise _not_found() from exc
    except (RosterValidationError, StateConflict) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except StateUnavailable as exc:
        raise HTTPException(status_code=503, detail="统一身份暂不可用") from exc


@router.get("/{flow_id}/roster/visibility")
def get_roster_visibility(flow_id: str, response: Response, actor: dict = Depends(get_current_flow_actor)):
    response.headers["Cache-Control"] = "no-store"
    try:
        return {"visibility": roster_visibility(flow_id, flow_owner_id(actor))}
    except KeyError as exc:
        raise _not_found() from exc


@router.put("/{flow_id}/roster/visibility")
def update_roster_visibility(
    flow_id: str, payload: RosterVisibilityRequest, actor: dict = Depends(get_current_flow_actor),
):
    try:
        return {"visibility": roster_visibility(flow_id, flow_owner_id(actor), payload.visibility)}
    except KeyError as exc:
        raise _not_found() from exc
