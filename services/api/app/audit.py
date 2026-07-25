from __future__ import annotations

from typing import Any

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AuditRecord
from app.security import AdminIdentity


def add_audit_record(
    session: AsyncSession,
    request: Request,
    identity: AdminIdentity,
    *,
    action: str,
    resource_type: str,
    resource_id: str | None = None,
    detail: dict[str, Any] | None = None,
) -> AuditRecord:
    record = AuditRecord(
        actor_subject=identity.subject,
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        request_id=request.state.request_id,
        peer_ip=getattr(request.state, "peer_ip", None),
        detail=detail or {},
    )
    session.add(record)
    return record
