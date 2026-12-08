"""Strict public request contracts for authenticated web Chat."""
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


Identifier = Annotated[str, Field(min_length=1, max_length=160)]


class GeneralContext(StrictModel):
    kind: Literal["general"]
    currentFlowId: Identifier | None = None
    currentInstanceId: Identifier | None = None


class StudentNodeContext(StrictModel):
    kind: Literal["student_node"]
    nodeInstanceId: Identifier
    fieldIds: list[Annotated[str, Field(min_length=1, max_length=100)]] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def unique_fields(self):
        if len(set(self.fieldIds)) != len(self.fieldIds):
            raise ValueError("字段不能重复")
        return self


class TeacherFlowContext(StrictModel):
    kind: Literal["teacher_flow"]
    flowId: Identifier
    scope: Literal["saved_draft", "published_version"]
    versionId: Identifier | None = None
    nodeKey: Identifier | None = None

    @model_validator(mode="after")
    def version_scope(self):
        if (self.scope == "published_version") != (self.versionId is not None):
            raise ValueError("发布版必须指定版本，草稿不接受发布版本标识")
        return self


class TeacherExportContext(StrictModel):
    kind: Literal["teacher_export"]
    jobId: Identifier


class HistoryMessage(StrictModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=2000)


class AssistRequest(StrictModel):
    audience: Literal["student", "teacher"]
    requestId: Annotated[str, Field(min_length=1, max_length=100, pattern=r"^[a-zA-Z0-9_-]+$")]
    context: Annotated[GeneralContext | StudentNodeContext | TeacherFlowContext | TeacherExportContext,
                       Field(discriminator="kind")]
    contextKey: str | None = Field(default=None, min_length=1, max_length=100)
    conversationId: Identifier | None = None
    conversationRevision: int | None = Field(default=None, ge=1)
    message: str = Field(min_length=1, max_length=2000)
    selectedText: str = Field(default="", max_length=2000)
    history: list[HistoryMessage] = Field(default_factory=list, max_length=8)

    @model_validator(mode="after")
    def valid_conversation(self):
        if ((self.conversationId is None) != (self.conversationRevision is None)
                or self.conversationId is not None and self.audience != "student"):
            raise ValueError("StuBuddy 会话参数无效")
        if not self.message.strip():
            raise ValueError("请输入问题")
        if self.context.kind == "general" and (
            (self.audience == "student" and self.context.currentFlowId is not None)
            or (self.audience == "teacher" and self.context.currentInstanceId is not None)
        ):
            raise ValueError("当前页面提示与角色不一致")
        if self.context.kind != "general" and ((self.context.kind == "student_node") != (self.audience == "student")):
            raise ValueError("上下文与登录角色不一致")
        if sum(len(item.content) for item in self.history) > 8000:
            raise ValueError("历史对话过长，请清空后重试")
        if len(self.history) % 2 or any(
            item.role != ("user" if index % 2 == 0 else "assistant")
            for index, item in enumerate(self.history)
        ):
            raise ValueError("历史对话顺序无效")
        return self


class StuBuddyControl(StrictModel):
    conversationId: Identifier
    revision: int = Field(ge=1)
    action: Literal["new", "clear", "capture", "continuation"]
    captureEnabled: bool | None = None
    continuationEnabled: bool | None = None

    @model_validator(mode="after")
    def valid_capture(self):
        if (self.action == "capture") != (self.captureEnabled is not None):
            raise ValueError("请明确记忆采集开关")
        if (self.action == "continuation") != (self.continuationEnabled is not None):
            raise ValueError("请明确跨端续聊开关")
        return self
