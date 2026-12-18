"""Explicit Decimal operators. No eval / dynamic expression execution."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Optional


SUPPORTED_OPERATORS = frozenset({"<", "<=", ">", ">=", "="})


def parse_decimal(value) -> Optional[Decimal]:
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    try:
        text = str(value).strip()
    except Exception:
        return None
    if text == "":
        return None
    try:
        number = Decimal(text)
    except (InvalidOperation, ValueError):
        return None
    if not number.is_finite():
        return None
    return number


def compare_decimal(operator: str, measured: Decimal, threshold: Decimal) -> bool:
    if operator not in SUPPORTED_OPERATORS:
        raise ValueError(f"unsupported operator: {operator}")
    if operator == "<":
        return measured < threshold
    if operator == "<=":
        return measured <= threshold
    if operator == ">":
        return measured > threshold
    if operator == ">=":
        return measured >= threshold
    return measured == threshold
