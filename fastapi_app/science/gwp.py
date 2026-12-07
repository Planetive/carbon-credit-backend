"""Versioned GWP libraries.

AR5 is the only selectable edition. Its values are the 100-year GWPs already
used by stationary combustion, mobile combustion, and purchased heat. AR6 is
named so a later register can be reviewed. It has no numbers and cannot be
selected. Historical results stay on the edition stored with them.
"""

from __future__ import annotations

from decimal import Decimal
from types import MappingProxyType
from typing import Mapping

from .errors import ScientificRejection

AR5_EDITION = "AR5"
AR6_EDITION = "AR6"

# IPCC Fifth Assessment Report, 100-year GWP, without climate-carbon feedback.
AR5_SOURCE = (
    "IPCC Fifth Assessment Report, 100-year global warming potential, "
    "without climate-carbon feedback. CO2 1, CH4 28, N2O 265."
)
AR5_GASES = MappingProxyType(
    {
        "CO2": Decimal("1"),
        "CH4": Decimal("28"),
        "N2O": Decimal("265"),
    }
)

# No AR6 numbers are stored. A verified register is still required.
AR6_SOURCE = (
    "IPCC Sixth Assessment Report is not loaded. "
    "Draft or unverified values are not an approved library."
)


def approved_editions() -> Mapping[str, Mapping[str, Decimal]]:
    """Editions a new calculation may use. AR6 is absent on purpose."""
    return MappingProxyType({AR5_EDITION: AR5_GASES})


def require_gwp(edition: str) -> Mapping[str, Decimal]:
    key = str(edition or "").strip().upper()
    if key == AR6_EDITION:
        raise ScientificRejection(
            "AR6 is not approved and is not selectable. Existing results stay on AR5."
        )
    found = approved_editions().get(key)
    if found is None:
        raise ScientificRejection(f"Unsupported GWP edition: {edition}")
    return found


def refuse_edition_change(stored: Mapping[str, object], requested_edition: str) -> Mapping[str, object]:
    """Return the stored record unchanged. Another edition cannot replace it."""
    pinned = str(stored.get("gwp_version") or "").strip().upper()
    requested = str(requested_edition or "").strip().upper()
    if not pinned:
        raise ScientificRejection("A saved result has no GWP edition, so it cannot be recalculated.")
    if pinned != requested:
        raise ScientificRejection(
            f"This result is pinned to {pinned}. Recalculation with {requested or 'another edition'} is refused."
        )
    require_gwp(pinned)
    return stored
