"""Factor selection through the existing approved-library matcher.

Draft, unverified, and unmatched rows are not usable. Geography and year are
not substituted. This module does not import factor values.
"""

from __future__ import annotations

from typing import Iterable

from fastapi_app.factor_library import APPROVED, LibraryFactor, MatchQuery, match_factors

from .errors import ScientificRejection


def reject_unapproved(status: str) -> None:
    if str(status or "").strip().lower() != APPROVED:
        raise ScientificRejection(
            "This factor is not approved. Draft and unverified values cannot be used."
        )


def select_approved_factor(query: MatchQuery, catalog: Iterable[LibraryFactor]) -> LibraryFactor:
    result = match_factors(query, catalog)
    if not result.available:
        raise ScientificRejection(result.message)
    return result.factors[0]
