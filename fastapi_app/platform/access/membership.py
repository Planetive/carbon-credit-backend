"""Membership status. No imports from auth or routers."""

from __future__ import annotations

from typing import Optional


def membership_is_active(status_value: Optional[str]) -> bool:
    if status_value is None or str(status_value).strip() == "":
        return True
    return str(status_value).lower() == "active"
