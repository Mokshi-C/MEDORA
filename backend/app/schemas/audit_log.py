from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from app.models.enums import AuditActorType
from app.schemas.common import ORMBaseModel


class AuditLogResponse(ORMBaseModel):
    """Public audit trail entry (omits client IP address)."""

    id: UUID
    actor_user_id: UUID | None
    actor_type: AuditActorType
    actor_label: str | None
    action: str
    entity_type: str
    entity_id: UUID | None
    emergency_id: UUID | None
    previous_state: dict[str, Any] | None
    new_state: dict[str, Any] | None
    metadata_json: dict[str, Any] | None
    request_id: str | None
    created_at: datetime
