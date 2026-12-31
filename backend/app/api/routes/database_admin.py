from typing import Any

from fastapi import APIRouter, Cookie, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field
from fastapi.responses import FileResponse

from app.repositories.database_admin import (
    DatabaseAdminError,
    delete_admin_row,
    get_admin_table_schema,
    list_admin_rows,
    list_admin_tables,
    reset_student_password,
    update_admin_row,
)
from app.core.database import get_connection
from app.services.user_identity import read_user_session, require_management_capability


def database_manager(
    response: Response,
    moyin_user_session: str | None = Cookie(default=None),
) -> dict:
    record, user = read_user_session(moyin_user_session)
    response.headers["Cache-Control"] = "no-store"
    return {**require_management_capability(user, "database.manage"), "_managementRecord": record}


router = APIRouter(dependencies=[Depends(database_manager)])


@router.get("/extensions/status")
def extension_status():
    from app.core.extension_state import status
    return status()


@router.post("/backup")
def application_backup():
    # A teacher/super-admin session is not an engineering credential. The full
    # bundle contains private chat and must stay on the operator's filesystem.
    raise HTTPException(403, "完整备份包含个人私密数据，请使用本机运维备份入口")


class UpdateRowRequest(BaseModel):
    key: dict[str, Any]
    changes: dict[str, Any]
    reason: str = Field(min_length=1, max_length=300)


class DeleteRowRequest(BaseModel):
    key: dict[str, Any]
    reason: str = Field(min_length=1, max_length=300)


class ResetStudentPasswordRequest(BaseModel):
    reason: str = Field(min_length=1, max_length=300)


@router.get("/tables")
def tables() -> list[dict[str, object]]:
    return list_admin_tables()


@router.get("/tables/{table}/schema")
def table_schema(table: str) -> dict[str, object]:
    try:
        return get_admin_table_schema(table)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="数据表不存在") from exc


@router.get("/tables/{table}/rows")
def table_rows(
    table: str,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> dict[str, object]:
    try:
        return list_admin_rows(table, limit, offset)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="数据表不存在") from exc


@router.patch("/tables/{table}/rows")
def patch_table_row(
    table: str,
    payload: UpdateRowRequest,
    admin: dict[str, object] = Depends(database_manager),
) -> dict[str, object]:
    try:
        return update_admin_row(
            table,
            payload.key,
            payload.changes,
            payload.reason,
            str(admin["userId"]),
            management_record=admin["_managementRecord"],
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="数据表或记录不存在") from exc
    except DatabaseAdminError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.delete("/tables/{table}/rows")
def delete_table_row(
    table: str,
    payload: DeleteRowRequest,
    admin: dict[str, object] = Depends(database_manager),
) -> dict[str, object]:
    try:
        return delete_admin_row(
            table,
            payload.key,
            payload.reason,
            str(admin["userId"]),
            management_record=admin["_managementRecord"],
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="数据表或记录不存在") from exc
    except DatabaseAdminError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/student-accounts/{student_id}/reset-password")
def reset_password(
    student_id: int,
    payload: ResetStudentPasswordRequest,
    admin: dict[str, object] = Depends(database_manager),
) -> dict[str, object]:
    try:
        # Resolve the target account to its canonical identity in the same
        # request before invoking the legacy numeric-storage adapter.
        with get_connection() as connection:
            account = connection.execute(
                "SELECT user_id, user_generation FROM student_accounts "
                "WHERE id = ? AND status = 'active' AND account_kind = 'normal'",
                (student_id,),
            ).fetchone()
        if account is None or not account["user_id"] or not account["user_generation"]:
            raise KeyError(student_id)
        return reset_student_password(
            student_id=student_id,
            reason=payload.reason,
            actor_id=str(admin["userId"]),
            expected_user_id=account["user_id"],
            expected_user_generation=account["user_generation"],
            management_record=admin["_managementRecord"],
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="学生账号不存在") from exc
    except DatabaseAdminError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
