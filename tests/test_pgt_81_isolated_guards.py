"""PGT.8.1 isolated environment guards."""

from __future__ import annotations

import pytest

from fastapi_app.pgt import isolated_guards as guards
from fastapi_app.pgt.classification_service import classification_enabled


def test_synthetic_seed_refuses_without_markers(monkeypatch):
    monkeypatch.delenv("PGT_ALLOW_SYNTHETIC_SEEDS", raising=False)
    monkeypatch.delenv("PGT_ISOLATED_ENVIRONMENT", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)
    with pytest.raises(SystemExit):
        guards.require_synthetic_seed_allowed("demo.py")


def test_synthetic_seed_refuses_production(monkeypatch):
    monkeypatch.setenv("PGT_ALLOW_SYNTHETIC_SEEDS", "1")
    monkeypatch.setenv("PGT_ISOLATED_ENVIRONMENT", "1")
    monkeypatch.setenv("APP_ENV", "production")
    with pytest.raises(SystemExit):
        guards.require_synthetic_seed_allowed("demo.py")


def test_synthetic_seed_allows_isolated(monkeypatch):
    monkeypatch.setenv("PGT_ALLOW_SYNTHETIC_SEEDS", "1")
    monkeypatch.setenv("PGT_ISOLATED_ENVIRONMENT", "1")
    monkeypatch.setenv("APP_ENV", "isolated_local")
    guards.require_synthetic_seed_allowed("demo.py")


def test_classification_blocked_on_production_without_isolated(monkeypatch):
    monkeypatch.setenv("PGT_CLASSIFICATION_ENABLED", "1")
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.delenv("PGT_ISOLATED_ENVIRONMENT", raising=False)
    assert classification_enabled() is False


def test_classification_allowed_in_dev_and_isolated(monkeypatch):
    monkeypatch.setenv("PGT_CLASSIFICATION_ENABLED", "1")
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    monkeypatch.delenv("PGT_ISOLATED_ENVIRONMENT", raising=False)
    assert classification_enabled() is True
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("PGT_ISOLATED_ENVIRONMENT", "1")
    assert classification_enabled() is True
