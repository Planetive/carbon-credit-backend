"""Fail-closed environment guards for isolated PGT tooling and pilot flags."""

from __future__ import annotations

import os
from typing import Optional


PRODUCTION_LIKE = frozenset({"production", "prod", "staging"})


def app_environment() -> str:
    return (os.environ.get("APP_ENV") or os.environ.get("ENVIRONMENT") or "").strip().lower()


def is_production_like() -> bool:
    return app_environment() in PRODUCTION_LIKE


def isolated_environment_authorized() -> bool:
    """Positive marker written by scripts/pgt_local_environment.py into api.env."""
    return os.environ.get("PGT_ISOLATED_ENVIRONMENT") == "1"


def classification_pilot_allowed() -> bool:
    """Local-pilot classification may run only when explicitly enabled and not on prod-like hosts
    unless the process is marked as the authorized isolated stack.
    """
    if os.environ.get("PGT_CLASSIFICATION_ENABLED") != "1":
        return False
    if is_production_like() and not isolated_environment_authorized():
        return False
    return True


def indicative_classification_allowed() -> bool:
    """Production-safe switch for the isolated, non-submittable indicative path only.

    Tenant and edit authorization remain enforced by the API dependencies/RLS. This
    flag does not enable proposal, submission, decision, or approval endpoints.
    """
    return os.environ.get("PGT_INDICATIVE_CLASSIFICATION_ENABLED") == "1"


def require_synthetic_seed_allowed(script_name: str) -> None:
    """Refuse demo/walkthrough/seed scripts outside authorized isolated stacks.

    Requires all of:
    - PGT_ALLOW_SYNTHETIC_SEEDS=1
    - PGT_ISOLATED_ENVIRONMENT=1
    - APP_ENV / ENVIRONMENT not production-like
    """
    if os.environ.get("PGT_ALLOW_SYNTHETIC_SEEDS") != "1":
        raise SystemExit(
            f"{script_name}: refused. Set PGT_ALLOW_SYNTHETIC_SEEDS=1 only on the isolated local stack."
        )
    if not isolated_environment_authorized():
        raise SystemExit(
            f"{script_name}: refused. PGT_ISOLATED_ENVIRONMENT=1 is required (isolated api.env)."
        )
    if is_production_like():
        raise SystemExit(
            f"{script_name}: refused. Synthetic seeds cannot run when APP_ENV/ENVIRONMENT is "
            f"{app_environment()!r}."
        )


def evidence_health_status() -> dict:
    """Internal readiness signals for evidence storage and ClamAV (never expose secrets)."""
    from . import document_storage as storage

    result: dict = {
        "storage": {"configured": False, "backend": None, "ok": False, "detail": None},
        "clamav": {"configured": False, "ok": False, "detail": None},
    }
    bucket = (os.environ.get("PGT_EVIDENCE_S3_BUCKET") or "").strip()
    local = (os.environ.get("PGT_EVIDENCE_LOCAL_ROOT") or "").strip()
    try:
        backend = storage.get_storage()
        result["storage"]["configured"] = True
        result["storage"]["backend"] = "s3" if bucket else "local"
        result["storage"]["ok"] = True
        result["storage"]["detail"] = type(backend).__name__
    except Exception as exc:  # noqa: BLE001
        result["storage"]["configured"] = bool(bucket or local)
        result["storage"]["backend"] = "s3" if bucket else ("local" if local else None)
        result["storage"]["ok"] = False
        result["storage"]["detail"] = str(exc)

    socket_path = (os.environ.get("PGT_EVIDENCE_CLAMD_SOCKET") or "").strip()
    port = (os.environ.get("PGT_EVIDENCE_CLAMD_PORT") or "").strip()
    result["clamav"]["configured"] = bool(socket_path) ^ bool(port)
    if not result["clamav"]["configured"]:
        result["clamav"]["detail"] = "set exactly one of PGT_EVIDENCE_CLAMD_SOCKET or PGT_EVIDENCE_CLAMD_PORT"
        return result
    # Probe by scanning a tiny clean buffer; unscanned means unreachable/misconfigured.
    import io

    status = storage.scan_upload(io.BytesIO(b"%PDF-1.4 clean-health-probe"))
    result["clamav"]["ok"] = status == "clean"
    result["clamav"]["detail"] = f"scan_status={status}"
    return result
