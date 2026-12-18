"""Audit logging helpers for administrative and operational traceability."""

from __future__ import annotations

from typing import Any

from flask import Request

from app.repositories.base import AuditLogRepository


def extract_client_ip(req: Request | None) -> str:
    """Safely extract client IP address from request headers or remote_addr."""
    if req is None:
        return ""
    forwarded = req.headers.get("X-Forwarded-For", "").split(",")[0].strip()
    return forwarded or (req.remote_addr or "")


def record_audit_event(
    audit_repo: AuditLogRepository,
    *,
    actor: dict[str, Any],
    action: str,
    target_type: str,
    target_id: str,
    details: dict[str, Any] | None = None,
    ip_address: str = "",
) -> dict[str, Any]:
    """Persist an immutable audit log event tied to the responsible user."""
    return audit_repo.create_audit_log(
        {
            "actor_id": actor.get("user_id", ""),
            "actor_name": actor.get("full_name", "System"),
            "actor_role": actor.get("role", "system"),
            "action": action,
            "target_type": target_type,
            "target_id": target_id,
            "details": details or {},
            "ip_address": ip_address,
        }
    )
