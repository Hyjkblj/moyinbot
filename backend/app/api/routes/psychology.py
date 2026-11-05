"""The same private self-report workflow for cookie and signed-bot students."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.services import psychology
from app.services.security import get_current_student, get_current_teacher


class PsychologyRoute(APIRoute):
    def get_route_handler(self):
        original = super().get_route_handler()

        async def handler(request: Request):
            try:
                response = await original(request)
            except RequestValidationError:
                # Pydantic's ordinary response includes input text. Never echo it.
                response = JSONResponse({"detail": "请求参数格式无效"}, status_code=422)
            except StarletteHTTPException as exc:
                response = JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers=exc.headers)
            response.headers.update({"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
            return response

        return handler


class PsychologyModel(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class StartSession(PsychologyModel):
    scaleId: str = Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_-]+$")
    version: str = Field(min_length=1, max_length=120)
    age: StrictInt = Field(ge=18, le=120)
    consentVersion: str = Field(min_length=1, max_length=80)
    consent: StrictBool


class SubmitSession(PsychologyModel):
    answers: dict[str, StrictInt] = Field(min_length=1, max_length=100)
    requestId: str = Field(min_length=8, max_length=100, pattern=r"^[A-Za-z0-9_-]+$")


class CreateSupportRequest(PsychologyModel):
    reason: str = Field(min_length=1, max_length=4000)
    consentVersion: str = Field(min_length=1, max_length=80)
    consent: StrictBool
    sharedResultId: str | None = Field(default=None, min_length=1, max_length=80)
    shareResultConsent: StrictBool = False
    requestId: str = Field(min_length=8, max_length=100, pattern=r"^[A-Za-z0-9_-]+$")


class UpdateSupportRequest(PsychologyModel):
    status: Literal["accepted", "contacted", "closed"]
    note: str = Field(default="", max_length=4000)
    expectedVersion: StrictInt = Field(ge=1)


def _cookie_student_id(student: Annotated[dict, Depends(get_current_student)]) -> int:
    return int(student["id"])


def create_student_router(student_id_dependency) -> APIRouter:
    router = APIRouter(route_class=PsychologyRoute)

    @router.get("/catalog")
    def catalog(student_id: int = Depends(student_id_dependency)):
        return psychology.catalog(student_id)

    @router.get("/scales/{scale_id}")
    def scale(scale_id: str, student_id: int = Depends(student_id_dependency)):
        return psychology.scale_detail(student_id, scale_id)

    @router.post("/sessions")
    def start(payload: StartSession, student_id: int = Depends(student_id_dependency)):
        return psychology.start_session(student_id, **payload.model_dump())

    @router.post("/sessions/{session_id}/submit")
    def submit(session_id: str, payload: SubmitSession, student_id: int = Depends(student_id_dependency)):
        return psychology.submit_session(student_id, session_id, **payload.model_dump())

    @router.get("/results")
    def results(student_id: int = Depends(student_id_dependency)):
        return psychology.list_results(student_id)

    @router.delete("/results/{result_id}")
    def delete_result(result_id: str, student_id: int = Depends(student_id_dependency)):
        return psychology.delete_result(student_id, result_id)

    @router.post("/requests")
    def create_request(payload: CreateSupportRequest, student_id: int = Depends(student_id_dependency)):
        return psychology.create_request(student_id, **payload.model_dump())

    @router.get("/requests")
    def requests(student_id: int = Depends(student_id_dependency)):
        return psychology.list_requests(student_id)

    @router.delete("/requests/{request_id}")
    def withdraw(request_id: str, student_id: int = Depends(student_id_dependency)):
        return psychology.withdraw_request(student_id, request_id)

    return router


student_router = create_student_router(_cookie_student_id)
staff_router = APIRouter(route_class=PsychologyRoute)


@staff_router.get("/requests")
def staff_requests(teacher: Annotated[dict, Depends(get_current_teacher)],
                   limit: int = Query(default=100, ge=1, le=100),
                   offset: int = Query(default=0, ge=0)):
    return psychology.staff_requests(int(teacher["id"]), limit=limit, offset=offset)


@staff_router.put("/requests/{request_id}")
def update_request(request_id: str, payload: UpdateSupportRequest,
                   teacher: Annotated[dict, Depends(get_current_teacher)]):
    return psychology.update_request(int(teacher["id"]), request_id, **payload.model_dump())
