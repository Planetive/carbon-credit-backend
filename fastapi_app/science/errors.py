"""Shared rejection for scientific validation. Not a calculation."""

from __future__ import annotations


class ScientificRejection(ValueError):
    """The request is missing required scientific data or asks for an unapproved source."""
