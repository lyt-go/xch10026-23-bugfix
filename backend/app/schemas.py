"""通用接口契约；模块字段由领域服务持有，不再为每个模块复制一份模型类。"""
from __future__ import annotations

from typing import Any, Generic, TypeVar

from pydantic import BaseModel, Field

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
    # 动作被关联业务阻断时，带回实际阻断记录与可继续办理的原申请号。
    blocking: dict[str, Any] | None = None
    # True 表示这是响应丢失后的重投，服务端复用了同一次已落库结果。
    replayed: bool = False


class EntryPayload(BaseModel):
    values: dict[str, Any] = Field(default_factory=dict)
    remark: str | None = None
    # 客户端生成的幂等键：网络断开后重投同一登记，服务端只认同一份回执。
    request_id: str | None = None


class ActionPayload(BaseModel):
    action: str
    remark: str | None = None
    # 客户端生成的幂等键：标记异常等动作响应丢失时，重投回到同一次生效结果。
    request_id: str | None = None
