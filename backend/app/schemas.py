"""通用接口契约；模块字段由领域服务持有，不再为每个模块复制一份模型类。"""
from __future__ import annotations

from typing import Any, Generic, TypeVar

from pydantic import AliasChoices, BaseModel, ConfigDict, Field

T = TypeVar("T")


class PageResult(BaseModel, Generic[T]):
    items: list[T]
    total: int
    page: int = 1
    size: int = 20


class ActionResult(BaseModel):
    ok: bool
    message: str
    entry: dict[str, Any] | None = None
    receipt: dict[str, Any] | None = None
    # 失败时给出机器可判定的原因，前端/值班员据此决定是重试还是重办。
    code: str | None = None
    detail: dict[str, Any] | None = None


class EntryPayload(BaseModel):
    values: dict[str, Any] = Field(default_factory=dict)
    remark: str | None = None


class ActionPayload(BaseModel):
    """动作请求。

    request_id：客户端为一次操作生成的稳定标识；回执丢失后原样重送时用于命中已有回执，
    既不会重复开工，也不会覆盖首次记录的实际作业时间。
    voyage/航次编号：同一站位编号出现在多个航次时，用于指定本次作业所属航次。
    """

    model_config = ConfigDict(populate_by_name=True)

    action: str
    remark: str | None = None
    request_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices("request_id", "requestId"),
    )
    voyage: str | None = Field(
        default=None,
        validation_alias=AliasChoices("voyage", "航次编号", "航次"),
    )
    actual_time: str | None = Field(
        default=None,
        validation_alias=AliasChoices("actual_time", "actualTime", "实际作业时间"),
    )
