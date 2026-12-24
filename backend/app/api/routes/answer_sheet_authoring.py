"""Private teacher operations under the existing workflow route."""

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field

from app.domain.answer_sheet_authoring import ManuscriptError
from app.repositories.answer_sheet_migrations import MigrationConflict, apply, report, rollback
from app.repositories.workflows import DuplicateFlowNameError
from app.services.answer_sheet_authoring import (
    compile_manuscript,
    export_text,
    generate_candidate,
    owned_authoring,
    simulate,
)
from app.services.audit_llm_client import AuditLLMError
from app.services.audit_model_connections import PublisherModelNotConfigured
from app.services.security import flow_owner_id, get_current_flow_actor

router = APIRouter()


def _teacher_actor(actor: Annotated[dict, Depends(get_current_flow_actor)]) -> dict:
    if actor.get("accountType") != "teacher":
        raise HTTPException(status_code=401, detail="teacher session required")
    return actor


class AuthoringRequest(BaseModel):
    model_config = {"extra": "forbid"}
    config: dict[str, Any]
    operation: Literal["compile", "export", "preview", "generate"]
    manuscript: str = Field(default="", max_length=100_000)
    gradingKey: dict[str, Any] = Field(default_factory=dict)
    answers: dict[str, Any] = Field(default_factory=dict)
    forms: dict[str, dict[str, Any]] = Field(default_factory=dict)
    description: str = Field(default="", max_length=10_000)
    modelCardId: str = Field(default="", max_length=64)


@router.post("/{flow_id}/nodes/{node_key}/answer-sheet/authoring")
def authoring_route(
    flow_id: str,
    node_key: str,
    payload: AuthoringRequest,
    response: Response,
    teacher: Annotated[dict, Depends(_teacher_actor)],
):
    response.headers["Cache-Control"] = "no-store"
    teacher_id = flow_owner_id(teacher)
    try:
        owned_authoring(flow_id, teacher_id)
        if payload.operation == "compile":
            return compile_manuscript(payload.config, node_key, payload.manuscript)
        if payload.operation == "export":
            return export_text(payload.config, node_key, payload.gradingKey)
        if payload.operation == "preview":
            return simulate(payload.config, node_key, payload.answers, payload.forms)
        if not payload.description.strip() or not payload.modelCardId:
            raise ValueError("请填写生成描述并选择模型卡")
        return generate_candidate(
            payload.config, node_key, payload.description, payload.modelCardId, teacher_id
        )
    except KeyError as exc:
        raise HTTPException(404, "流程或答题卡不存在") from exc
    except ManuscriptError as exc:
        raise HTTPException(422, {"message": str(exc), "line": exc.line}) from exc
    except (AuditLLMError, PublisherModelNotConfigured) as exc:
        raise HTTPException(422, "模型生成暂不可用，请继续手工编写或检查模型卡配置") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


class MigrationRequest(BaseModel):
    model_config = {"extra": "forbid"}
    fingerprint: str = Field(min_length=64, max_length=64)
    name: str = Field(default="", max_length=120)


@router.get("/{flow_id}/nodes/{node_key}/answer-sheet/migration")
def migration_report_route(
    flow_id: str,
    node_key: str,
    response: Response,
    teacher: Annotated[dict, Depends(_teacher_actor)],
):
    response.headers["Cache-Control"] = "no-store"
    try:
        return report(flow_id, node_key, flow_owner_id(teacher))
    except KeyError as exc:
        raise HTTPException(404, "流程或答题卡不存在") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/{flow_id}/nodes/{node_key}/answer-sheet/migration")
def migration_apply_route(
    flow_id: str,
    node_key: str,
    payload: MigrationRequest,
    response: Response,
    teacher: Annotated[dict, Depends(_teacher_actor)],
):
    response.headers["Cache-Control"] = "no-store"
    try:
        return apply(flow_id, node_key, flow_owner_id(teacher), payload.fingerprint, payload.name)
    except KeyError as exc:
        raise HTTPException(404, "流程或答题卡不存在") from exc
    except (MigrationConflict, DuplicateFlowNameError) as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/{flow_id}/nodes/{node_key}/answer-sheet/migration/rollback")
def migration_rollback_route(
    flow_id: str,
    node_key: str,
    payload: MigrationRequest,
    response: Response,
    teacher: Annotated[dict, Depends(_teacher_actor)],
):
    response.headers["Cache-Control"] = "no-store"
    try:
        return rollback(flow_id, node_key, flow_owner_id(teacher), payload.fingerprint)
    except KeyError as exc:
        raise HTTPException(404, "流程或答题卡不存在") from exc
    except MigrationConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/{flow_id}/nodes/{node_key}/answer-sheet/grades")
def grades_route(
    flow_id: str,
    node_key: str,
    response: Response,
    teacher: Annotated[dict, Depends(_teacher_actor)],
    format: Literal["json", "csv"] = "json",
):
    from app.repositories.teacher_node_exports import get_node_submission_export, published_version_for_reviewer

    response.headers["Cache-Control"] = "no-store"
    try:
        try:
            flow = owned_authoring(flow_id, flow_owner_id(teacher))
            version_id = flow["publishedVersionId"]
        except KeyError:
            version_id = published_version_for_reviewer(flow_id, teacher)
        if not version_id:
            raise ValueError("答题卡发布后可查看成绩")
        selection = get_node_submission_export(
            version_id,
            node_key,
            flow_owner_id(teacher),
            grade_only=True,
            reviewer=teacher,
        )
        rows = [
            {
                "studentNo": student.student_no,
                "name": student.name,
                "status": student.submission_status,
                "submittedAt": student.submitted_at,
                "score": student.grade.get("score"),
                "maxScore": student.grade.get("maxScore"),
                "questionResults": student.grade.get("questionResults", []),
                "unavailableReason": "显示快照缺失或失效，需要重新提交"
                if student.submission_status and not student.grade
                else None,
            }
            for student in selection.students
        ]
        if format == "json":
            return {"versionId": version_id, "rows": rows}
        import csv
        from io import StringIO

        output = StringIO()
        writer = csv.writer(output)
        writer.writerow(["学号", "姓名", "状态", "提交时间", "得分", "满分", "成绩状态"])

        def cell(value):
            text = "" if value is None else str(value)
            return "'" + text if text.startswith(("=", "+", "-", "@", "\t", "\r")) else text

        for row in rows:
            writer.writerow(
                [
                    cell(row[key])
                    for key in (
                        "studentNo",
                        "name",
                        "status",
                        "submittedAt",
                        "score",
                        "maxScore",
                        "unavailableReason",
                    )
                ]
            )
        return Response(
            content=("\ufeff" + output.getvalue()).encode("utf-8"),
            media_type="text/csv",
            headers={
                "Cache-Control": "no-store",
                "Content-Disposition": 'attachment; filename="answer-sheet-grades.csv"',
            },
        )
    except KeyError as exc:
        raise HTTPException(404, "流程或答题卡不存在") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
