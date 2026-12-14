"""Re-export scrubbed audit logging primitives for HP-OS Auth."""

from __future__ import annotations

from .allowlist import (
    SENSITIVE_AUDIT_KEYS,
    append_audit_event,
    default_audit_path,
    read_audit_events,
    scrub_audit_details,
)

__all__ = [
    "SENSITIVE_AUDIT_KEYS",
    "append_audit_event",
    "default_audit_path",
    "read_audit_events",
    "scrub_audit_details",
]
