"""Teacher review endpoints for explainable learning-flow risk signals."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.repositories.student_progress import (
    list_teacher_risk_page,
    review_risk_assessment,
)
from app.services.security import get_current_teacher

router = APIRouter()


class RiskReviewRequest(BaseModel):
    status: Literal["confirmed", "dismissed"]
    note: str = Field(default="", max_length=1000)


@router.get("/student-risk")
def get_student_risk(
    teacher: Annotated[dict[str, object], Depends(get_current_teacher)],
    band: Literal["insufficient", "low", "medium", "high"] | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> dict[str, object]:
    """Return explainable learning-process risk signals for the teacher's flows."""
    return list_teacher_risk_page(
        int(teacher["id"]),
        is_super_admin=teacher.get("role") == "super_admin",
        band=band,
        limit=limit,
        offset=offset,
    )


@router.put("/student-risk/{assessment_id}/review")
def review_student_risk(
    assessment_id: str,
    payload: RiskReviewRequest,
    teacher: Annotated[dict[str, object], Depends(get_current_teacher)],
) -> dict[str, object]:
    try:
        return review_risk_assessment(
            assessment_id,
            int(teacher["id"]),
            is_super_admin=teacher.get("role") == "super_admin",
            status=payload.status,
            note=payload.note,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="风险评估不存在或无权访问") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
