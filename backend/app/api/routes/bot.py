"""Small, allow-listed API surface for AstrBot/WeCom integrations."""

from __future__ import annotations

import html
from typing import Annotated, Literal
from urllib.parse import quote, urlsplit
from uuid import UUID

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, model_validator
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.routes.auth import replace_browser_session
from app.core.config import settings
from app.core.database import get_connection
from app.core.extension_state import StateConflict, StateUnavailable, subject_key, validate_subject
from app.domain.answer_sheet import AnswerSheetSubmissionError
from app.domain.form_fields import FormAnswerValidationError
from app.domain.task_access import TaskError
from app.repositories import bound_flow_runtime, stubuddy
from app.repositories.audit_jobs import AuditJobConflictError, retry_audit_job_for_user
from app.repositories.bot_outbox import (
    OutboxConflictError,
    ack_event,
    claim_events,
    fail_event,
)
from app.repositories.bot_work_summary import student_work_progress, student_work_summary
from app.repositories.flow_instances import (
    RuntimeConflictError,
    RuntimeDeadlineError,
    get_instance,
)
from app.repositories.flow_roster import RosterAccessError
from app.repositories.student_companion import (
    apply_personality_event,
    create_memory,
    get_affect_state,
    get_notification_preferences,
    list_memories,
    set_memory_status,
    set_notification_enabled,
    update_memory,
    upsert_notification_preferences,
)
from app.repositories.student_reflection import (
    ReflectionConflictError,
    append_companion_turn,
    apply_chat_reflection,
    get_companion_context,
    set_companion_enabled,
)
from app.services.bot_class_codes import (
    ClassBindCodeError,
    issue_class_bind_codes,
    preview_class_bind_codes,
    revoke_unused_codes,
)
from app.services.bot_integration import (
    BotBindingError,
    BotIntegrationError,
    BotOperatorBindingError,
    BotSsoError,
    BotSsoPasswordRequired,
    consume_bind_code,
    consume_sso_token,
    create_bind_code,
    create_sso_token,
    get_operator_student_binding,
    get_operator_user_binding,
    resolve_binding,
    revoke_bindings,
    write_bot_audit,
)
from app.services.bot_request_auth import verify_bot_request
from app.services.bot_task_identity import receiver_record
from app.services.personal_filling import validate_with_filling_preview
from app.services.security import (
    get_current_administrator,
)

BOT_RESPONSE_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


class BotRoute(APIRoute):
    def get_route_handler(self):
        original_handler = super().get_route_handler()

        async def handler(request: Request):
            try:
                response = await original_handler(request)
            except StarletteHTTPException as exc:
                response = JSONResponse(
                    {"detail": exc.detail}, status_code=exc.status_code, headers=exc.headers
                )
            except TaskError as exc:
                response = JSONResponse({"detail": {"code": exc.code, "message": str(exc)}}, status_code=exc.status)
            except (StateConflict, BotBindingError):
                response = JSONResponse({"detail": "用户绑定或代次已变化，请重新获取身份"}, status_code=409)
            except StateUnavailable:
                response = JSONResponse({"detail": "统一用户状态暂不可用，请稍后重试"}, status_code=503)
            except RequestValidationError:
                # Validation responses must not echo a binding code or SSO token.
                response = JSONResponse({"detail": "请求参数格式无效"}, status_code=422)
            response.headers.update(BOT_RESPONSE_HEADERS)
            return response

        return handler


router = APIRouter(route_class=BotRoute)


class BindCodeRequest(BaseModel):
    role: Literal["student", "teacher"] | None = None
    account: str | None = Field(default=None, min_length=1, max_length=64)
    name: str | None = Field(default=None, min_length=1, max_length=64)
    userId: str | None = Field(default=None, min_length=1, max_length=100)
    userGeneration: str | None = Field(default=None, min_length=1, max_length=100)

    @model_validator(mode="after")
    def validate_target(self):
        canonical = self.userId is not None or self.userGeneration is not None
        if canonical and (not self.userId or not self.userGeneration or self.role or self.account or self.name):
            raise ValueError("请只提供完整的规范用户身份，或完整的兼容账号信息")
        if not canonical and not (self.role and self.account and self.name):
            raise ValueError("请提供规范用户身份或角色、账号和姓名")
        return self


class BindConsumeRequest(BaseModel):
    code: str = Field(min_length=4, max_length=32)
    requestId: UUID | None = None
    expectedBindingId: str | None = Field(default=None, min_length=1, max_length=100)
    expectedBoundAt: str | None = Field(default=None, min_length=1, max_length=64)
    expectedUnbound: bool | None = None


class BindingMutationRequest(BaseModel):
    requestId: UUID | None = None
    expectedBindingId: str | None = Field(default=None, min_length=1, max_length=100)
    expectedBoundAt: str | None = Field(default=None, min_length=1, max_length=64)


class CanonicalUserTargetRequest(BaseModel):
    userGeneration: str = Field(min_length=1, max_length=100)


class NotificationEnabledRequest(BaseModel):
    enabled: bool
    requestId: UUID | None = None
    expectedBindingId: str = Field(min_length=1, max_length=100)
    expectedBoundAt: str = Field(min_length=1, max_length=64)


class ClassBindCodeRequest(BaseModel):
    # Empty string is the existing roster's explicit "unassigned class" group.
    className: str = Field(max_length=128)


class ClassBindCodeIssueRequest(ClassBindCodeRequest):
    digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    requestId: UUID


class RevokeUnusedCodesRequest(BaseModel):
    codeIds: list[UUID] = Field(min_length=1, max_length=1000)


class DraftRequest(BaseModel):
    payload: dict[str, object]
    expectedDraftRevision: int | None = Field(default=None, ge=0)


class SubmitRequest(BaseModel):
    payload: dict[str, object]
    expectedDraftRevision: int | None = Field(default=None, ge=0)
    idempotencyKey: str = Field(min_length=1, max_length=100)


class NotificationFailureRequest(BaseModel):
    error: str = Field(min_length=1, max_length=1000)
    retryable: bool = True


class SsoRequest(BaseModel):
    redirectPath: str = Field(default="/student", min_length=1, max_length=512)


class StudentMemoryRequest(BaseModel):
    content: object
    memoryType: Literal["preference", "fact", "learning_event", "goal", "support_signal"] = "preference"
    sourceType: Literal["explicit_command", "confirmed_chat", "business_event", "manual", "legacy_json"] = "explicit_command"
    sourceRef: str | None = Field(default=None, max_length=200)
    confidence: float = Field(default=1.0, ge=0, le=1)
    status: Literal["proposed", "active"] = "proposed"
    consentScope: str = Field(default="assistant_context", max_length=120)
    validUntil: str | None = Field(default=None, max_length=64)


class StudentMemoryUpdateRequest(BaseModel):
    content: object
    confidence: float | None = Field(default=None, ge=0, le=1)


class CompanionBoundRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expectedBindingId: str = Field(min_length=1, max_length=100)
    expectedBoundAt: str = Field(min_length=1, max_length=64)


class CompanionTurnRequest(CompanionBoundRequest):
    sourceRef: str = Field(min_length=1, max_length=200)
    userText: str = Field(min_length=1, max_length=8000)
    assistantText: str = Field(default="", max_length=8000)


class CompanionEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid")
    turnId: str = Field(min_length=1, max_length=100)
    quote: str = Field(min_length=1, max_length=2000)


class CompanionMemoryAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["create", "update", "merge", "retire"]
    memoryId: str | None = Field(default=None, max_length=100)
    memoryIds: list[str] = Field(default_factory=list, max_length=10)
    memoryVersion: int | None = Field(default=None, ge=1)
    memoryVersions: dict[str, int] = Field(default_factory=dict)
    content: str | None = Field(default=None, max_length=1000)
    memoryType: Literal["preference", "fact", "learning_event", "goal", "support_signal"] = "fact"
    confidence: float = Field(default=.5, ge=0, le=1, allow_inf_nan=False)
    evidence: list[CompanionEvidence] = Field(min_length=1, max_length=24)


class CompanionAffect(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["steady", "supportive", "gentle", "encouraging", "focused", "concerned"]
    intensity: float = Field(ge=0, le=1, allow_inf_nan=False)
    evidence: list[CompanionEvidence] = Field(min_length=1, max_length=24)


class CompanionProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    warmth: float = Field(ge=0, le=1, allow_inf_nan=False)
    directness: float = Field(ge=0, le=1, allow_inf_nan=False)
    initiative: float = Field(ge=0, le=1, allow_inf_nan=False)
    detail: float = Field(ge=0, le=1, allow_inf_nan=False)
    evidence: list[CompanionEvidence] = Field(min_length=1, max_length=24)
    reason: str = Field(default="", max_length=1000)


class CompanionReflectionRequest(CompanionBoundRequest):
    sourceTurnIds: list[str] = Field(min_length=1, max_length=24)
    expectedVersion: int = Field(ge=1)
    expectedAffectVersion: int | None = Field(default=None, ge=1)
    memoryActions: list[CompanionMemoryAction] = Field(default_factory=list, max_length=12)
    affect: CompanionAffect | None = None
    profile: CompanionProfile | None = None


class CompanionPreferenceRequest(CompanionBoundRequest):
    enabled: bool


class NotificationPreferenceRequest(BaseModel):
    channel: str = Field(min_length=1, max_length=80)
    enabled: bool = False
    eventTypes: list[str] = Field(default_factory=list, max_length=30)
    quietStart: str | None = Field(default=None, max_length=10)
    quietEnd: str | None = Field(default=None, max_length=10)
    timezone: str = Field(default="Asia/Shanghai", max_length=80)
    maxPerDay: int = Field(default=3, ge=0, le=100)
    escalationPolicy: dict[str, object] = Field(default_factory=dict)


class PersonalityEventRequest(BaseModel):
    accountId: int | None = Field(default=None, gt=0)
    userId: str | None = Field(default=None, min_length=1, max_length=100)
    userGeneration: str | None = Field(default=None, min_length=1, max_length=100)
    eventType: Literal[
        "published",
        "due_soon",
        "overdue",
        "submitted",
        "review_rejected",
        "approved",
        "student_feedback",
        "manual_reset",
    ]
    sourceRef: str | None = Field(default=None, max_length=200)
    reason: dict[str, object] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_subject_target(self):
        canonical = self.userId is not None or self.userGeneration is not None
        if canonical:
            if not self.userId or not self.userGeneration or self.accountId is not None:
                raise ValueError("请只提供完整规范用户身份")
        elif self.accountId is None:
            raise ValueError("请提供规范用户身份或兼容账号 ID")
        return self


async def _service_identity(request: Request) -> dict[str, str]:
    return await verify_bot_request(request)


def _bot_identity(
    service: Annotated[dict[str, str], Depends(_service_identity)],
) -> dict[str, object]:
    try:
        identity = resolve_binding(
            corp_id=service["corpId"],
            platform=service["platform"],
            wecom_user_id=service["userId"],
        )
    except BotBindingError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if not _active_account(str(identity["role"]), int(identity["accountId"])):
        raise HTTPException(status_code=403, detail="Moyin 账号已停用")
    # Anchor legacy bindings outside the owner transaction used to resolve them.
    role, account_id = str(identity["role"]), int(identity["accountId"])
    legacy = identity.get("moyinUserId") == f"{role}:{account_id}"
    if legacy or role == "student":
        from app.services.user_identity import ensure_account_mapping

        try:
            subject = str(identity.get("subjectKey") or "")
            if not legacy:
                _bot_user_pair(identity)
            if (subject_key(role, account_id) != subject or (legacy
                    and identity.get("moyinUserGeneration") != subject.rsplit(":", 1)[-1])):
                raise StateConflict("旧绑定账号代次已变更")
            # Canonical accounts can still have old roster/instance rows from
            # before login migration. Reconcile them before opening task SQL.
            mapping = ensure_account_mapping(role, account_id, subject)
            identity = {**identity, "moyinUserId": mapping["userId"],
                        "moyinUserGeneration": mapping["userGeneration"]}
        except (StateConflict, ValueError) as exc:
            raise HTTPException(403, "统一用户代次已失效，请重新绑定") from exc
        except StateUnavailable as exc:
            raise HTTPException(503, "统一用户身份暂不可用") from exc
    return identity


def _student_id(identity: dict[str, object]) -> int:
    if identity.get("role") != "student":
        raise HTTPException(status_code=403, detail="当前绑定账号不是学生")
    if identity.get("mustChangePassword"):
        raise HTTPException(status_code=403, detail="请先在 Moyin 网页修改初始密码")
    if not identity.get("phoneBound"):
        raise HTTPException(status_code=403, detail="请先在 Moyin 网页绑定手机号")
    return int(identity["accountId"])


def _bot_user_pair(identity: dict[str, object]) -> tuple[str, str]:
    """Return the bound canonical identity with its current account-generation fence."""
    user_id = identity.get("moyinUserId")
    generation = identity.get("moyinUserGeneration")
    if not isinstance(user_id, str) or not user_id or not isinstance(generation, str) or not generation:
        raise HTTPException(status_code=403, detail="当前机器人绑定缺少有效的统一用户代次")
    role, account_id = str(identity.get("role") or ""), identity.get("accountId")
    if role not in {"student", "teacher"} or type(account_id) is not int:
        raise HTTPException(status_code=403, detail="当前机器人绑定主体无效")
    table = "student_accounts" if role == "student" else "teacher_accounts"
    with get_connection() as connection:
        row = connection.execute(
            f"SELECT user_id,user_generation FROM {table} WHERE id=? AND status='active'", (account_id,)
        ).fetchone()
    if (row is None or not row["user_id"] or not row["user_generation"]
            or (str(row["user_id"]), str(row["user_generation"])) != (user_id, generation)):
        raise HTTPException(status_code=403, detail="统一用户代次已失效，请重新绑定")
    from app.repositories.users import resolve_user_subject

    try:
        subject = resolve_user_subject(user_id, generation)["subjectKey"]
        if (subject != subject_key(role, account_id)
                or (identity.get("subjectKey") is not None and identity["subjectKey"] != subject)):
            raise StateConflict("绑定主体已变更")
    except (StateConflict, ValueError) as exc:
        raise HTTPException(403, "统一用户代次已失效，请重新绑定") from exc
    except StateUnavailable as exc:
        raise HTTPException(503, "统一用户身份暂不可用") from exc
    return user_id, generation


def _continuation_identity(identity):
    if identity.get("mustChangePassword"):
        raise HTTPException(403, "请先在 Moyin 网页修改初始密码")
    if not identity.get("phoneBound"):
        raise HTTPException(403, "请先在 Moyin 网页绑定手机号")
    user_id, generation = _bot_user_pair(identity)
    return int(identity["accountId"]), {"user_id": user_id, "user_generation": generation}


def _active_account(role: str, account_id: int) -> bool:
    table = "student_accounts" if role == "student" else "teacher_accounts"
    account_kind_clause = " AND account_kind = 'normal'" if role == "student" else ""
    with get_connection() as connection:
        row = connection.execute(
            f"SELECT 1 FROM {table} WHERE id = ? AND status = 'active'{account_kind_clause}",
            (account_id,),
        ).fetchone()
    return row is not None


@router.post("/bind-codes")
def issue_bind_code(
    payload: BindCodeRequest,
    teacher: Annotated[dict[str, object], Depends(get_current_administrator)],
) -> dict[str, object]:
    """Issue a one-time code for a canonical user or a legacy UI selector."""
    manages_accounts = "account.manage" in teacher["managementCapabilities"]
    canonical_target = payload.userId is not None
    if canonical_target:
        from app.repositories.administrator_roles import target_account

        with get_connection() as connection:
            role, row = target_account(connection, payload.userId, payload.userGeneration)
        if row["status"] != "active" or (role == "student" and row["account_kind"] != "normal"):
            raise HTTPException(status_code=409, detail="目标用户已停用或不可绑定")
        account = str(row["student_no"] if role == "student" else row["employee_no"])
        name = str(row["name"])
    else:
        role = payload.role
        account = payload.account.strip()
        name = payload.name.strip()
        if role == "student" and not manages_accounts:
            raise HTTPException(status_code=403, detail="仅管理员可以为普通用户生成绑定码")
        with get_connection() as connection:
            if role == "student":
                row = connection.execute(
                    """
                    SELECT id, student_no, name
                    FROM student_accounts
                    WHERE student_no = ? AND name = ? AND status = 'active'
                      AND account_kind = 'normal'
                    """,
                    (account, name),
                ).fetchone()
            else:
                row = connection.execute(
                    """
                    SELECT id, employee_no, name
                    FROM teacher_accounts
                    WHERE employee_no = ? AND name = ? AND status = 'active'
                    """,
                    (account, name),
                ).fetchone()
                if row is not None and not manages_accounts and int(row["id"]) != int(teacher["id"]):
                    raise HTTPException(status_code=403, detail="管理员只能为本人生成绑定码")
        if row is None:
            raise HTTPException(status_code=404, detail="未找到匹配的 Moyin 账号")
    try:
        code, expires_at = create_bind_code(
            account_role=role,
            account_id=int(row["id"]),
            created_by_teacher_id=int(teacher["id"]),
            issuer_user_id=teacher.get("userId"), issuer_generation=teacher.get("userGeneration"),
            target_user_id=payload.userId if canonical_target else None,
            target_user_generation=payload.userGeneration if canonical_target else None,
            management_record=teacher["_managementRecord"],
        )
    except BotIntegrationError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    response = {
        "code": code,
        "expiresAt": expires_at,
        "role": role,
        "account": account,
        "name": name,
    }
    if canonical_target:
        response.update(userId=payload.userId, userGeneration=payload.userGeneration)
    return response


@router.post("/bind-codes/class-preview")
def preview_class_codes(
    payload: ClassBindCodeRequest,
    _teacher: Annotated[dict[str, object], Depends(get_current_administrator)],
) -> dict[str, object]:
    try:
        preview = preview_class_bind_codes(payload.className)
        preview["items"] = [
            {key: value for key, value in item.items() if key not in {"userId", "userGeneration"}}
            for item in preview["items"]
        ]
        return preview
    except ClassBindCodeError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@router.post("/bind-codes/class-issue")
def issue_class_codes(
    payload: ClassBindCodeIssueRequest,
    teacher: Annotated[dict[str, object], Depends(get_current_administrator)],
) -> dict[str, object]:
    try:
        return issue_class_bind_codes(
            payload.className, digest=payload.digest, request_id=str(payload.requestId),
            teacher_id=int(teacher["id"]), issuer_user_id=teacher.get("userId"), issuer_generation=teacher.get("userGeneration"),
            management_record=teacher["_managementRecord"],
        )
    except ClassBindCodeError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@router.post("/bind-codes/revoke-unused")
def revoke_codes(
    payload: RevokeUnusedCodesRequest,
    teacher: Annotated[dict[str, object], Depends(get_current_administrator)],
) -> dict[str, int]:
    try:
        return {"revokedCount": revoke_unused_codes(
            [str(code_id) for code_id in payload.codeIds], teacher_id=int(teacher["id"]),
            issuer_user_id=teacher.get("userId"), issuer_generation=teacher.get("userGeneration"),
            management_record=teacher["_managementRecord"],
        )}
    except BotIntegrationError as exc:
        raise HTTPException(409, detail=str(exc)) from exc


@router.post("/bind/consume")
def consume_binding(
    payload: BindConsumeRequest,
    service: Annotated[dict[str, str], Depends(_service_identity)],
) -> dict[str, object]:
    try:
        return consume_bind_code(
            code=payload.code,
            corp_id=service["corpId"],
            platform=service["platform"],
            wecom_user_id=service["userId"],
            request_id=str(payload.requestId) if payload.requestId else None,
            expected_binding_id=payload.expectedBindingId,
            expected_bound_at=payload.expectedBoundAt,
            expected_unbound=payload.expectedUnbound,
        )
    except BotBindingError as exc:
        write_bot_audit(
            "bot.binding.denied",
            actor_id="bot-service",
            entity_id="binding",
            details={"reason": str(exc)},
        )
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/unbind")
def unbind_self(
    identity: Annotated[dict[str, object], Depends(_bot_identity)],
    payload: BindingMutationRequest | None = None,
) -> dict[str, object]:
    payload = payload or BindingMutationRequest()
    if payload.expectedBindingId and payload.expectedBindingId != str(identity["bindingId"]):
        raise HTTPException(status_code=409, detail="学生绑定已变更，请重新发起解绑")
    if payload.expectedBoundAt and payload.expectedBoundAt != str(identity["boundAt"]):
        raise HTTPException(status_code=409, detail="学生绑定已变更，请重新发起解绑")
    try:
        return revoke_bindings(
            account_role=str(identity["role"]), account_id=int(identity["accountId"]),
            binding_id=str(identity["bindingId"]), actor_id=f"binding:{identity['bindingId']}",
            expected_bound_at=str(identity["boundAt"]),
            request_id=str(payload.requestId) if payload.requestId else None,
        )
    except BotBindingError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/accounts/{account_role}/{account_id}/revoke")
def revoke_account_bindings(
    account_role: Literal["student", "teacher"],
    account_id: int,
    teacher: Annotated[dict[str, object], Depends(get_current_administrator)],
) -> dict[str, bool]:
    try:
        revoke_bindings(
            account_role=account_role, account_id=account_id, actor_id="administrator",
            issuer_account_id=int(teacher["id"]), issuer_user_id=teacher.get("userId"),
            issuer_generation=teacher.get("userGeneration"),
            management_record=teacher["_managementRecord"],
        )
    except BotBindingError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"revoked": True}


@router.post("/users/{user_id}/bindings/revoke")
def revoke_canonical_user_bindings(
    user_id: str,
    payload: CanonicalUserTargetRequest,
    teacher: Annotated[dict[str, object], Depends(get_current_administrator)],
) -> dict[str, bool]:
    from app.repositories.administrator_roles import target_account

    with get_connection() as connection:
        role, row = target_account(connection, user_id, payload.userGeneration)
    try:
        revoke_bindings(
            account_role=role,
            account_id=int(row["id"]),
            actor_id="administrator",
            issuer_account_id=int(teacher["id"]),
            issuer_user_id=teacher.get("userId"),
            issuer_generation=teacher.get("userGeneration"),
            target_user_id=user_id, target_user_generation=payload.userGeneration,
            management_record=teacher["_managementRecord"],
        )
    except BotBindingError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"revoked": True}


@router.get("/me")
def bot_me(identity: Annotated[dict[str, object], Depends(_bot_identity)]) -> dict[str, object]:
    result = dict(identity)
    result["stubuddyContinuationEnabled"] = False
    if (identity.get("platform") == "wecom_ai_bot"
            and not identity.get("mustChangePassword") and identity.get("phoneBound")):
        try:
            account_id, scope = _continuation_identity(identity)
            result["stubuddyContinuationEnabled"] = stubuddy.continuation_status(
                account_id, str(identity["bindingId"]), str(identity["bindingGeneration"]),
                _authorization=identity, **scope,
            )
        except (StateConflict, StateUnavailable):
            pass
    return result


@router.get("/student/stubuddy-context")
def bot_student_stubuddy_context(
    identity: Annotated[dict[str, object], Depends(_bot_identity)],
    binding_id: str = Query(min_length=1, max_length=100),
    binding_generation: str = Query(min_length=1, max_length=100),
) -> list[dict[str, str]]:
    account_id, scope = _continuation_identity(identity)
    if identity.get("platform") != "wecom_ai_bot":
        return []
    if (identity["bindingId"], identity["bindingGeneration"]) != (binding_id, binding_generation):
        raise HTTPException(409, "用户绑定已变化，请重新获取身份")
    try:
        return stubuddy.continuation_context(
            account_id, "wecom", expected_binding_id=binding_id,
            expected_binding_generation=binding_generation,
            _authorization=identity, **scope,
        )
    except StateUnavailable:
        raise HTTPException(503, "跨端对话上下文暂不可用") from None
    except StateConflict:
        raise HTTPException(409, "用户绑定已变化，请重新获取身份") from None


@router.get("/student/flows")
def bot_student_flows(
    identity: Annotated[dict[str, object], Depends(_bot_identity)],
) -> list[dict[str, object]]:
    return [{key: item[key] for key in ("flowId", "instanceId", "publishedAt", "name", "status", "lastActiveAt")}
            for item in bound_flow_runtime.assignments(receiver_record(identity))]


@router.get("/student/instances")
def bot_student_instances(
    identity: Annotated[dict[str, object], Depends(_bot_identity)],
) -> list[dict[str, object]]:
    return bound_flow_runtime.instances(receiver_record(identity))


@router.get("/student/progress")
def bot_student_progress(
    identity: Annotated[dict[str, object], Depends(_bot_identity)],
    offset: int = Query(default=0, ge=0, le=10000),
    limit: int = Query(default=50, ge=1, le=50),
) -> dict[str, object]:
    """Return paginated OA facts without progress caches, prediction or risk."""
    try:
        return student_work_progress(identity, offset=offset, limit=limit)
    except BotBindingError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/student/work-summary")
def bot_student_work_summary(
    identity: Annotated[dict[str, object], Depends(_bot_identity)],
    flowId: str | None = Query(default=None, max_length=100),
    offset: int = Query(default=0, ge=0, le=10000),
    limit: int = Query(default=20, ge=1, le=50),
    search: str | None = Query(default=None, min_length=1, max_length=160),
) -> dict[str, object]:
    try:
        return student_work_summary(identity, flow_id=flowId, offset=offset, limit=limit, search=search)
    except BotBindingError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/student/memories")
def bot_student_memories(
    identity: Annotated[dict[str, object], Depends(_bot_identity)],
    includeProposed: bool = Query(default=False),
    limit: int = Query(default=50, ge=1, le=100),
) -> list[dict[str, object]]:
    """Return only memories belonging to the current canonical binding."""
    return list_memories(_continuation_identity(identity)[0], _authorization=identity, include_proposed=includeProposed, limit=limit, **_personal_scope(identity))


def _personal_scope(identity):
    return _continuation_identity(identity)[1]


def _companion_binding(identity: dict[str, object], payload: CompanionBoundRequest | None = None) -> tuple[int, str]:
    account_id, _ = _continuation_identity(identity)
    binding_id = str(identity["bindingId"])
    if payload is not None and (
        payload.expectedBindingId != binding_id or payload.expectedBoundAt != str(identity["boundAt"])
    ):
        raise HTTPException(status_code=409, detail="用户绑定已变更，请重新读取个人上下文")
    return account_id, binding_id


@router.get("/student/companion")
def bot_student_companion(
    identity: Annotated[dict[str, object], Depends(_bot_identity)],
) -> dict[str, object]:
    try:
        return get_companion_context(*_companion_binding(identity), _authorization=identity, **_personal_scope(identity))
    except ReflectionConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/student/companion/turns")
def bot_append_companion_turn(
    payload: CompanionTurnRequest,
    identity: Annotated[dict[str, object], Depends(_bot_identity)],
) -> dict[str, object]:
    try:
        return append_companion_turn(
            *_companion_binding(identity, payload), source_ref=payload.sourceRef,
            user_text=payload.userText, assistant_text=payload.assistantText,
            expected_bound_at=payload.expectedBoundAt, _authorization=identity,
            **_personal_scope(identity),
        )
    except ReflectionConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/student/companion/reflections")
def bot_apply_companion_reflection(
    payload: CompanionReflectionRequest,
    identity: Annotated[dict[str, object], Depends(_bot_identity)],
) -> dict[str, object]:
    try:
        return apply_chat_reflection(
            *_companion_binding(identity, payload), source_turn_ids=payload.sourceTurnIds,
            expected_version=payload.expectedVersion,
            expected_affect_version=payload.expectedAffectVersion,
            memory_actions=[item.model_dump() for item in payload.memoryActions],
            affect=payload.affect.model_dump() if payload.affect is not None else None,
            profile=payload.profile.model_dump() if payload.profile is not None else None,
            expected_bound_at=payload.expectedBoundAt, _authorization=identity,
            **_personal_scope(identity),
        )
    except ReflectionConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.put("/student/companion/preferences")
def bot_companion_preferences(
    payload: CompanionPreferenceRequest,
    identity: Annotated[dict[str, object], Depends(_bot_identity)],
) -> dict[str, object]:
    try:
        return set_companion_enabled(
            *_companion_binding(identity, payload), enabled=payload.enabled,
            expected_bound_at=payload.expectedBoundAt, _authorization=identity,
            **_personal_scope(identity),
        )
    except ReflectionConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/student/memories")
def bot_create_student_memory(
    payload: StudentMemoryRequest,
    identity: Annotated[dict[str, object], Depends(_bot_identity)],
) -> dict[str, object]:
    try:
        return create_memory(
            _continuation_identity(identity)[0],
            content=payload.content,
            memory_type=payload.memoryType,
            source_type=payload.sourceType,
            source_ref=payload.sourceRef,
            confidence=payload.confidence,
            status=payload.status,
            consent_scope=payload.consentScope,
            valid_until=payload.validUntil, _authorization=identity,
            **_personal_scope(identity),
        )
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/student/memories/{memory_id}/confirm")
def bot_confirm_student_memory(
    memory_id: str,
    identity: Annotated[dict[str, object], Depends(_bot_identity)],
) -> dict[str, object]:
    memory = set_memory_status(_continuation_identity(identity)[0], memory_id, "active", _authorization=identity, **_personal_scope(identity))
    if memory is None:
        raise HTTPException(status_code=404, detail="记忆不存在或已删除")
    return memory


@router.patch("/student/memories/{memory_id}")
def bot_update_student_memory(
    memory_id: str,
    payload: StudentMemoryUpdateRequest,
    identity: Annotated[dict[str, object], Depends(_bot_identity)],
) -> dict[str, object]:
    try:
        memory = update_memory(
            _continuation_identity(identity)[0],
            memory_id,
            content=payload.content,
            confidence=payload.confidence, _authorization=identity,
            **_personal_scope(identity),
        )
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if memory is None:
        raise HTTPException(status_code=404, detail="记忆不存在或已删除")
    return memory


@router.delete("/student/memories/{memory_id}")
def bot_delete_student_memory(
    memory_id: str,
    identity: Annotated[dict[str, object], Depends(_bot_identity)],
) -> dict[str, bool]:
    deleted = set_memory_status(_continuation_identity(identity)[0], memory_id, "deleted", _authorization=identity, **_personal_scope(identity))
    if deleted is None:
        raise HTTPException(status_code=404, detail="记忆不存在或已删除")
    return {"deleted": True}


@router.get("/student/affect-state")
def bot_student_affect_state(
    identity: Annotated[dict[str, object], Depends(_bot_identity)],
) -> dict[str, object]:
    state = get_affect_state(_continuation_identity(identity)[0], _authorization=identity, **_personal_scope(identity))
    # Internal reason/event ids are intentionally omitted from the student UI.
    return {
        "mode": state["mode"],
        "intensity": state["intensity"],
        "lastTransitionAt": state["lastTransitionAt"],
        "expiresAt": state["expiresAt"],
        "manualOverride": state["manualOverride"],
    }


@router.get("/student/notification-preferences")
def bot_student_notification_preferences(
    identity: Annotated[dict[str, object], Depends(_bot_identity)],
) -> list[dict[str, object]]:
    return get_notification_preferences(_continuation_identity(identity)[0], _authorization=identity, **_personal_scope(identity))


@router.put("/student/notification-preferences")
def bot_update_student_notification_preferences(
    payload: NotificationPreferenceRequest,
    identity: Annotated[dict[str, object], Depends(_bot_identity)],
) -> dict[str, object]:
    try:
        return upsert_notification_preferences(
            _continuation_identity(identity)[0],
            channel=payload.channel,
            enabled=payload.enabled,
            event_types=payload.eventTypes,
            quiet_start=payload.quietStart,
            quiet_end=payload.quietEnd,
            timezone=payload.timezone,
            max_per_day=payload.maxPerDay,
            escalation_policy=payload.escalationPolicy, _authorization=identity,
            **_personal_scope(identity),
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.patch("/student/notification-preferences/enabled")
def bot_set_notification_enabled(
    payload: NotificationEnabledRequest,
    identity: Annotated[dict[str, object], Depends(_bot_identity)],
) -> dict[str, object]:
    if payload.expectedBindingId != str(identity["bindingId"]):
        raise HTTPException(status_code=409, detail="用户绑定已变更，请重新读取个人上下文")
    if payload.expectedBoundAt != str(identity["boundAt"]):
        raise HTTPException(status_code=409, detail="用户绑定已变更，请重新读取个人上下文")
    try:
        return set_notification_enabled(
            _continuation_identity(identity)[0], channel=str(identity["platform"]), enabled=payload.enabled,
            binding_id=str(identity["bindingId"]), bound_at=str(identity["boundAt"]),
            request_id=str(payload.requestId) if payload.requestId else None,
            _authorization=identity, **_personal_scope(identity),
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/student/flows/{flow_id}/enter")
def bot_enter_flow(
    flow_id: str, identity: Annotated[dict[str, object], Depends(_bot_identity)]
) -> dict[str, object]:
    try:
        receiver = receiver_record(identity)
        return get_instance(bound_flow_runtime.enter(receiver, flow_id), receiver=receiver)
    except RosterAccessError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="流程不存在或尚未发布") from exc


@router.get("/student/instances/{instance_id}")
def bot_get_instance(
    instance_id: str, identity: Annotated[dict[str, object], Depends(_bot_identity)]
) -> dict[str, object]:
    try:
        return get_instance(instance_id, receiver=receiver_record(identity))
    except (KeyError, RosterAccessError) as exc:
        raise HTTPException(status_code=404, detail="流程实例不存在或无权访问") from exc


@router.put("/student/nodes/{node_instance_id}/draft")
def bot_save_draft(
    node_instance_id: str,
    payload: DraftRequest,
    identity: Annotated[dict[str, object], Depends(_bot_identity)],
) -> dict[str, object]:
    try:
        receiver = receiver_record(identity)
        instance_id = bound_flow_runtime.write_node(receiver, node_instance_id, payload.payload, payload.expectedDraftRevision)
        return get_instance(instance_id, receiver=receiver)
    except (KeyError, RosterAccessError, RuntimeConflictError, AnswerSheetSubmissionError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/student/nodes/{node_instance_id}/submit")
def bot_submit(
    node_instance_id: str,
    payload: SubmitRequest,
    identity: Annotated[dict[str, object], Depends(_bot_identity)],
) -> dict[str, object]:
    try:
        receiver = receiver_record(identity)
        instance_id = bound_flow_runtime.write_node(
            receiver, node_instance_id, payload.payload, payload.expectedDraftRevision, operation=payload.idempotencyKey,
        )
        return get_instance(instance_id, receiver=receiver)
    except (
        KeyError,
        RosterAccessError,
        RuntimeConflictError,
        RuntimeDeadlineError,
        AnswerSheetSubmissionError,
        FormAnswerValidationError,
    ) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/student/nodes/{node_instance_id}/audit/retry")
def bot_retry_audit(
    node_instance_id: str,
    identity: Annotated[dict[str, object], Depends(_bot_identity)],
) -> dict[str, object]:
    try:
        receiver = receiver_record(identity)
        instance_id = retry_audit_job_for_user(
            node_instance_id, receiver["userId"], receiver["userGeneration"], receiver=receiver,
        )
        return get_instance(instance_id, receiver=receiver)
    except (KeyError, RosterAccessError, AuditJobConflictError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


def _worker_identity(service: dict[str, str]) -> tuple[str, str]:
    """Return the signed channel and worker identity for notification calls."""
    channel_id = str(service.get("channelId") or service.get("corpId") or "").strip()
    worker_id = str(service.get("userId") or "").strip()
    if not channel_id or not worker_id or not worker_id.startswith("worker:"):
        raise HTTPException(status_code=403, detail="通知 Worker 身份无效")
    return channel_id, worker_id


@router.get("/operator/students/{account_id}/binding")
def bot_operator_student_binding(
    account_id: int,
    channel_id: Annotated[str, Query(min_length=1, max_length=256)],
    teacher: Annotated[dict[str, object], Depends(get_current_administrator)],
) -> dict[str, object]:
    """Let an authenticated administrator inspect one current notification binding."""
    try:
        return get_operator_student_binding(account_id=account_id, channel_id=channel_id)
    except BotOperatorBindingError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@router.get("/operator/users/{user_id}/binding")
def bot_operator_user_binding(
    user_id: str,
    user_generation: Annotated[str, Query(alias="userGeneration", min_length=1, max_length=128)],
    channel_id: Annotated[str, Query(alias="channel_id", min_length=1, max_length=256)],
    administrator: Annotated[dict[str, object], Depends(get_current_administrator)],
) -> dict[str, object]:
    """Inspect one user's current WeCom binding by canonical identity."""
    try:
        return get_operator_user_binding(
            user_id=user_id,
            user_generation=user_generation,
            channel_id=channel_id,
        )
    except BotOperatorBindingError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@router.get("/operator/students/{account_id}")
def bot_operator_student(
    account_id: int,
    service: Annotated[dict[str, str], Depends(_service_identity)],
) -> dict[str, object]:
    """Return the minimal student display data needed by the CLI operator.

    The operator uses this endpoint only to compare a Moyin student's real
    name with the display name of a currently visible WeCom single chat.  It
    is restricted to the signed notification-worker namespace and deliberately
    excludes phone numbers, passwords, binding codes, and binding details.
    """
    _worker_identity(service)
    if service.get("platform") != "wecom_ai_bot":
        raise HTTPException(status_code=403, detail="仅企业微信机器人可以查询 CLI 学生信息")
    with get_connection() as connection:
        row = connection.execute(
            """
            SELECT id, student_no, name
            FROM student_accounts
            WHERE id = ? AND status = 'active' AND account_kind = 'normal'
            """,
            (account_id,),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="学生账号不存在或已停用")
    return {
        "accountId": int(row["id"]),
        "studentNo": str(row["student_no"]),
        "name": str(row["name"]),
    }


@router.post("/personality-events")
def record_personality_event(
    payload: PersonalityEventRequest,
    service: Annotated[dict[str, str], Depends(_service_identity)],
) -> dict[str, object]:
    """Project a verified Moyin business event into expression state.

    This endpoint is restricted to the signed worker namespace.  AstrBot
    conversations cannot choose an account id or create an event directly.
    """
    _worker_identity(service)
    scope = {}
    if payload.userId is not None:
        from app.repositories.users import resolve_user_subject

        try:
            subject = resolve_user_subject(payload.userId, payload.userGeneration)["subjectKey"]
            role, account_id = validate_subject(subject)
        except ValueError as exc:
            raise HTTPException(409, "用户主体或代次已失效") from exc
        scope = {"user_id": payload.userId, "user_generation": payload.userGeneration}
    else:
        role, account_id = "student", payload.accountId
    if not _active_account(role, account_id):
        raise HTTPException(status_code=404, detail="用户账号不存在或已停用")
    try:
        return apply_personality_event(
            account_id,
            event_type=payload.eventType,
            source_ref=payload.sourceRef,
            reason=payload.reason,
            **scope,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _notification_response(item: dict[str, object]) -> dict[str, object]:
    payload = dict(item.get("payload") or {})
    flow_id = payload.get("flowId")
    if (isinstance(flow_id, str) and flow_id
            and not any(payload.get(key) for key in ("url", "h5Url", "loginUrl", "openCommand"))):
        try:
            # The durable notification contains only a task target, never a
            # personal SSO token. Existing instances open directly; a newly
            # published task is entered after the receiver authenticates.
            instance_id = payload.get("flowInstanceId")
            if isinstance(instance_id, str) and instance_id:
                target = f"instanceId={quote(instance_id, safe='')}"
            else:
                target = f"openFlow={quote(flow_id, safe='')}"
            payload["h5Url"] = (
                f"{_public_origin()}/workspace?section=flows&view=received&{target}"
            )
        except HTTPException:
            payload["openCommand"] = "/moyin flows"
    return {
        "id": item.get("id"),
        "eventKey": item.get("eventKey"),
        "eventType": item.get("event_type"),
        "businessKey": item.get("business_key"),
        "accountRole": item.get("account_role"),
        "accountId": item.get("account_id"),
        "moyinUserId": item.get("moyin_user_id"),
        "moyinUserGeneration": item.get("moyin_user_generation"),
        "payload": payload,
        "status": item.get("status"),
        "attempts": item.get("attempts", 0),
        "maxAttempts": item.get("max_attempts"),
        "leaseUntil": item.get("lease_until"),
        "bindingId": item.get("bindingId"),
        "boundAt": item.get("boundAt"),
        "bindingGeneration": item.get("bindingGeneration"),
        "channelId": item.get("channelId"),
        "platform": item.get("platform"),
        "userId": item.get("userId"),
        "lastError": item.get("last_error"),
        "createdAt": item.get("created_at"),
    }


@router.post("/notifications/claim")
def claim_notifications(
    service: Annotated[dict[str, str], Depends(_service_identity)],
    payload: dict[str, object] | None = None,
) -> dict[str, object]:
    """Lease pending notifications for the signed AstrBot worker."""
    channel_id, worker_id = _worker_identity(service)
    raw_limit = (payload or {}).get("limit", 20)
    raw_lease = (payload or {}).get("leaseSeconds", 120)
    try:
        limit = int(raw_limit)
        lease_seconds = int(raw_lease)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="通知领取参数无效") from exc
    events = claim_events(
        channel_id=channel_id,
        worker_id=worker_id,
        platform=service["platform"],
        limit=limit,
        lease_seconds=lease_seconds,
    )
    return {"events": [_notification_response(item) for item in events]}


@router.post("/notifications/{event_id}/ack")
def acknowledge_notification(
    event_id: str,
    service: Annotated[dict[str, str], Depends(_service_identity)],
) -> dict[str, object]:
    _, worker_id = _worker_identity(service)
    try:
        result = ack_event(event_id, worker_id)
    except OutboxConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"event": _notification_response(result)}


@router.post("/notifications/{event_id}/validate")
def validate_notification_delivery(
    event_id: str,
    service: Annotated[dict[str, str], Depends(_service_identity)],
) -> dict[str, object]:
    channel_id, worker_id = _worker_identity(service)
    try:
        return validate_with_filling_preview(event_id, worker_id, channel_id=channel_id,
                                             platform=service["platform"])
    except (OutboxConflictError, ValueError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/notifications/{event_id}/fail")
def fail_notification(
    event_id: str,
    payload: NotificationFailureRequest,
    service: Annotated[dict[str, str], Depends(_service_identity)],
) -> dict[str, object]:
    _, worker_id = _worker_identity(service)
    try:
        result = fail_event(
            event_id,
            worker_id,
            payload.error,
            retryable=payload.retryable,
        )
    except OutboxConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"event": _notification_response(result)}


def _public_origin() -> str:
    base = settings.bot_public_base_url.strip().rstrip("/")
    try:
        parsed = urlsplit(base)
        valid_base = (
            parsed.scheme in {"http", "https"}
            and parsed.hostname
            and parsed.username is None
            and parsed.password is None
            and not parsed.path
            and not parsed.query
            and not parsed.fragment
            and not any(character.isspace() for character in base)
            and "\\" not in base
        )
        port = parsed.port
        host = parsed.hostname or ""
        host = f"[{host}]" if ":" in host else host.encode("idna").decode("ascii")
    except (ValueError, UnicodeError):
        valid_base = False
    if not valid_base or (settings.app_env == "production" and parsed.scheme != "https"):
        raise HTTPException(
            status_code=503, detail="请配置固定且有效的 BOT_PUBLIC_BASE_URL（生产环境必须 HTTPS）"
        )
    # Browser Origin omits default ports and uses a canonical hostname.
    port_suffix = (
        f":{port}"
        if port is not None and (parsed.scheme, port) not in {("http", 80), ("https", 443)}
        else ""
    )
    return f"{parsed.scheme}://{host}{port_suffix}"


@router.post("/sso-url")
def bot_sso_url(
    payload: SsoRequest,
    identity: Annotated[dict[str, object], Depends(_bot_identity)],
) -> JSONResponse:
    if not _active_account(str(identity["role"]), int(identity["accountId"])):
        raise HTTPException(status_code=403, detail="Moyin 账号已停用")
    base = _public_origin()
    try:
        redirect_path = payload.redirectPath
        if identity["role"] == "teacher" and redirect_path == "/student":
            redirect_path = "/academic-flow"
        token, expires_at = create_sso_token(
            account_role=str(identity["role"]),
            account_id=int(identity["accountId"]),
            binding_id=str(identity["bindingId"]),
            redirect_path=redirect_path, _authorization=identity,
        )
    except BotSsoPasswordRequired:
        return JSONResponse({"url": f"{base}/login", "expiresAt": None})
    except BotSsoError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    url = f"{base}/api/bot/sso/consume?token={quote(token, safe='')}"
    return JSONResponse(
        {"url": url, "expiresAt": expires_at},
        headers={"Cache-Control": "no-store"},
    )


@router.get("/sso/consume")
def confirm_sso(
    token: str = Query(min_length=32, max_length=128, pattern=r"^[A-Za-z0-9_-]+$"),
) -> HTMLResponse:
    # Link previews must never consume credentials or create a browser session.
    escaped_token = html.escape(token, quote=True)
    return HTMLResponse(
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        "<title>登录 Moyin</title></head><body><main><h1>登录 Moyin</h1>"
        "<p>请确认要使用此链接登录 Moyin。链接只能使用一次，请勿转发。</p>"
        '<form method="post" action="/api/bot/sso/consume" autocomplete="off">'
        f'<input type="hidden" name="token" value="{escaped_token}">'
        '<button type="submit">确认登录</button></form></main></body></html>',
        headers={
            "Content-Security-Policy": "default-src 'none'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
            "X-Frame-Options": "DENY",
        },
    )


def _sso_origin_allowed(request: Request) -> bool:
    """Validate the browser origin while supporting same-origin WebViews.

    Modern browsers send ``Origin`` for a form POST. Some embedded browsers
    omit it even when the page and form are same-origin, but expose Fetch
    Metadata instead. Only that narrowly scoped same-origin navigation is
    accepted as a fallback; an explicit, different Origin is always denied.
    """
    expected = _public_origin()
    origin = request.headers.get("Origin")
    if origin is not None:
        return origin == expected
    return (
        request.headers.get("Sec-Fetch-Site", "").lower() == "same-origin"
        and request.headers.get("Sec-Fetch-Mode", "").lower() == "navigate"
        and request.headers.get("Sec-Fetch-Dest", "").lower() == "document"
    )


@router.post("/sso/consume")
def consume_sso(
    request: Request,
    token: str = Form(min_length=32, max_length=128, pattern=r"^[A-Za-z0-9_-]+$"),
) -> RedirectResponse:
    if not _sso_origin_allowed(request):
        write_bot_audit(
            "bot.sso.denied",
            actor_id="browser",
            entity_id="sso",
            details={"reason": "cross-origin-or-missing-origin"},
        )
        raise HTTPException(status_code=403, detail="请从 Moyin 登录确认页提交登录请求")
    try:
        identity = consume_sso_token(token)
    except BotSsoError as exc:
        write_bot_audit(
            "bot.sso.denied", actor_id="browser", entity_id="sso", details={"reason": str(exc)}
        )
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    if not _active_account(str(identity["role"]), int(identity["accountId"])):
        raise HTTPException(status_code=401, detail="Moyin 账号已停用")
    redirect = RedirectResponse(identity["redirectPath"], status_code=303)
    replace_browser_session(redirect, request, identity["role"], str(identity["sessionToken"]))
    return redirect


@router.post("/student/sequence-events")
async def bot_sequence_events(request: Request,
    identity: Annotated[dict[str, object], Depends(_bot_identity)]):
    import json

    from app.core.extension_state import StateConflict
    from app.repositories.cognitive_sequence import ingest_chat
    user_id, user_generation = _bot_user_pair(identity)
    raw = await request.body()
    if len(raw) > 1024 * 1024:
        raise HTTPException(413, "事件批次超过1MiB")
    try:
        body = json.loads(raw)
        if (body["bindingId"] != identity["bindingId"]
                or body["expectedBoundAt"] != identity["boundAt"]
                or body["bindingGeneration"] != identity.get("bindingGeneration")):
            raise HTTPException(409, "绑定代次变化，旧事件已隔离")
        # The queue carries the canonical subject. The repository resolves the
        # legacy storage adapter only after checking both user ID and generation.
        return ingest_chat(None, body["bindingId"], body["expectedBoundAt"],
            body["bindingGeneration"], body["events"], user_id=user_id,
            user_generation=user_generation)
    except StateConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except (ValueError, TypeError, KeyError) as exc:
        raise HTTPException(422, "归档事件格式无效") from exc
