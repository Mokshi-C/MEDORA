from __future__ import annotations

from typing import Generic, TypeVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.models.enums import AuditActorType

T = TypeVar("T")


class ORMBaseModel(BaseModel):
    """Base schema supporting SQLAlchemy ORM attribute reading."""

    model_config = ConfigDict(from_attributes=True)


class StrictRequestModel(BaseModel):
    """Base request schema rejecting unexpected fields."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class AuditActorContext(StrictRequestModel):
    """Optional caller attribution recorded in audit_logs."""

    actor_user_id: UUID | None = None
    actor_type: AuditActorType = AuditActorType.SYSTEM
    actor_label: str | None = Field(default=None, max_length=100)
    request_id: str | None = Field(default=None, max_length=100)


class PaginatedResponse(BaseModel, Generic[T]):
    """Consistent paginated list envelope for API endpoints."""

    items: list[T]
    total: int = Field(ge=0)
    limit: int = Field(ge=1)
    offset: int = Field(ge=0)


class ErrorResponse(BaseModel):
    """Standard safe error payload returned by exception handlers."""

    detail: str
    code: str | None = None
