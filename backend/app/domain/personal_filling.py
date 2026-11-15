"""Explicit field semantics; no guesses from labels or submission counts."""

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class FillingSource(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    flowVersionId: str = Field(min_length=1, max_length=100)
    nodeKey: str = Field(min_length=1, max_length=100)
    valueFieldId: str | None = Field(default=None, min_length=1, max_length=100)
    eventKeyFieldId: str | None = Field(default=None, min_length=1, max_length=100)
    dateFieldId: str | None = Field(default=None, min_length=1, max_length=100)


class FillingRule(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    targetNodeKey: str = Field(min_length=1, max_length=100)
    targetFieldId: str = Field(min_length=1, max_length=100)
    operation: Literal["latest_value", "count_distinct_events"]
    periodLabel: str = Field(min_length=1, max_length=80)
    periodStart: date
    periodEnd: date
    scopeLabel: str = Field(min_length=1, max_length=100)
    unit: str = Field(default="", max_length=16)
    sources: list[FillingSource] = Field(min_length=1, max_length=64)

    @field_validator("periodLabel", "scopeLabel", "unit")
    @classmethod
    def single_line(cls, value: str) -> str:
        if any(ord(char) < 32 or char in "\x85\u2028\u2029" for char in value):
            raise ValueError("口径、单位和周期名必须是单行文字")
        return value

    @model_validator(mode="after")
    def explicit_semantics(self):
        if not 0 < (self.periodEnd - self.periodStart).days <= 3660:
            raise ValueError("周期须为左闭右开日期范围，最长十年")
        identities = [(item.flowVersionId, item.nodeKey) for item in self.sources]
        if len(set(identities)) != len(identities):
            raise ValueError("同一来源表单不能重复配置")
        for source in self.sources:
            if self.operation == "count_distinct_events":
                if not source.eventKeyFieldId or not source.dateFieldId or source.valueFieldId:
                    raise ValueError("活动计数必须配置事件编号和业务日期，不能使用累计数值字段")
                if source.eventKeyFieldId == source.dateFieldId:
                    raise ValueError("不能把业务日期字段当作独立事件编号")
            elif not source.valueFieldId or source.eventKeyFieldId:
                raise ValueError("最新值须指定数值/原值字段，不能配置事件计数")
        if self.operation == "latest_value" and len({bool(s.dateFieldId) for s in self.sources}) > 1:
            raise ValueError("同一规则不能混用业务日期和提交日期排序")
        return self


class FillingRulesRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expectedGeneration: int = Field(ge=0)
    rules: list[FillingRule] = Field(max_length=20)

    @model_validator(mode="after")
    def unique_targets(self):
        targets = [(item.targetNodeKey, item.targetFieldId) for item in self.rules]
        if len(set(targets)) != len(targets):
            raise ValueError("每个待填字段只能配置一个规则")
        if sum(len(item.sources) for item in self.rules) > 128:
            raise ValueError("一份配置最多引用 128 个来源表单")
        return self
