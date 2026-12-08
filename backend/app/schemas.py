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


class EntryPayload(BaseModel):
    values: dict[str, Any] = Field(default_factory=dict)
    remark: str | None = None


class ActionPayload(BaseModel):
    action: str
    remark: str | None = None
    # 铭牌换号迁移/扫码查验等跨模块动作携带的业务上下文（普通状态流转不使用）
    actor: str | None = None
    ranger: str | None = None
    code: str | None = None
    credential_id: str | None = None
    credential: dict[str, Any] | None = None
    at: str | None = None
    scanned_at: str | None = None
    item_type: str | None = None
    stop_after: str | None = None
    job_id: str | None = None
    claim_id: str | None = None
    tree_code: str | None = None
    install_point: str | None = None
    strict: bool = False
