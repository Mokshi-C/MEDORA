from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from app.models.audit_log import AuditLog
from app.models.enums import AuditActorType
from app.schemas.common import AuditActorContext


def record_audit_event(
    db: Session,
    *,
    action: str,
    entity_type: str,
    entity_id: UUID | None = None,
    emergency_id: UUID | None = None,
    previous_state: dict[str, Any] | None = None,
    new_state: dict[str, Any] | None = None,
    metadata_json: dict[str, Any] | None = None,
    audit: AuditActorContext | None = None,
    fallback_actor_type: AuditActorType = AuditActorType.SYSTEM,
    ip_address: str | None = None,
) -> AuditLog:
    """Append an AuditLog row to the caller's active transaction."""
    entry = AuditLog(
        actor_user_id=audit.actor_user_id if audit else None,
        actor_type=audit.actor_type if audit else fallback_actor_type,
        actor_label=audit.actor_label if audit else None,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        emergency_id=emergency_id,
        previous_state=previous_state,
        new_state=new_state,
        metadata_json=metadata_json,
        ip_address=ip_address,
        request_id=audit.request_id if audit else None,
    )
    db.add(entry)
    return entry
