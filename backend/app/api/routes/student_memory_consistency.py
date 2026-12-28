"""Student confirmation that the current submission is correct."""
from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app.repositories import memory_consistency_confirmations as confirmations
from app.services.security import get_current_student
from app.api.routes.student_flows import get_workflow_receiver, is_unified_receiver

router = APIRouter()
CurrentStudent = Annotated[dict[str, object], Depends(get_current_student)]
CurrentReceiver = Annotated[dict[str, object], Depends(get_workflow_receiver)]
_OPERATION = r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}$"


class ConfirmationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operationId: str = Field(min_length=1, max_length=256, strict=True, pattern=_OPERATION)
    submissionId: str = Field(min_length=1, max_length=256, strict=True, pattern=_OPERATION)
    targetFingerprint: str = Field(min_length=1, max_length=128, strict=True)
    conflictFingerprint: str = Field(min_length=1, max_length=128, strict=True)
    items: list[dict] = Field(min_length=1, max_length=20000)


@router.post("/node-instances/{node_instance_id}/memory-consistency/confirm")
def confirm_current(node_instance_id: str, payload: ConfirmationRequest, student: CurrentReceiver) -> dict:
    try:
        if is_unified_receiver(student):
            return confirmations.confirm(
                payload.submissionId, node_instance_id, None, payload.operationId,
                payload.targetFingerprint, payload.conflictFingerprint, payload.items,
                user_id=str(student["userId"]), user_generation=str(student["userGeneration"]),
            )
        return confirmations.confirm(payload.submissionId, node_instance_id, int(student["id"]),
                                     payload.operationId, payload.targetFingerprint,
                                     payload.conflictFingerprint, payload.items)
    except confirmations.ConfirmationConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="当前节点不存在") from exc
