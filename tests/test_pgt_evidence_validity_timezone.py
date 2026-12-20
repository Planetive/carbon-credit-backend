"""PGT evidence validity uses the Asia/Karachi business calendar on every host."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from fastapi_app.pgt.document_models import PgtDocument
from fastapi_app.pgt.documents import PGT_BUSINESS_TIMEZONE_NAME, _today, validity
from tests.test_pgt_61_portfolio_integrity import (
    _approved_facility_with_evidence,
    _assert_evidence_blocked,
    _overview,
)
from tests.test_pgt_6_portfolio_analytics import PGT, _client, _ready
from tests.test_uop_drafts import UopMemorySession

UTC = timezone.utc
KARACHI = ZoneInfo("Asia/Karachi")
UTC_HOST = ZoneInfo("UTC")

# 19:00 UTC is midnight in Asia/Karachi.
KARACHI_MIDNIGHT_UTC = datetime(2026, 12, 19, 19, 0, tzinfo=UTC)
JUST_BEFORE_KARACHI_MIDNIGHT_UTC = datetime(2026, 12, 19, 18, 59, 59, tzinfo=UTC)
UTC_MIDNIGHT = datetime(2026, 12, 20, 0, 0, tzinfo=UTC)


class _FrozenDateTime(datetime):
    instant = KARACHI_MIDNIGHT_UTC

    @classmethod
    def now(cls, tz=None):
        if tz is None:
            return cls.instant.replace(tzinfo=None)
        return cls.instant.astimezone(tz)


def _freeze(monkeypatch, instant):
    frozen = type("FrozenDateTime", (_FrozenDateTime,), {"instant": instant})
    monkeypatch.setattr("fastapi_app.pgt.documents.datetime", frozen)


def _host_date(instant, host_tz):
    return instant.astimezone(host_tz).date()


def _doc(expiry):
    return SimpleNamespace(issue_date=date(2024, 1, 1), expiry_date=expiry)


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("PGT_TAXONOMY_ENABLED", "1")
    monkeypatch.setenv("FINANCING_REGISTER_ENABLED", "1")
    monkeypatch.setenv("PGT_CLASSIFICATION_ENABLED", "1")
    db = UopMemorySession()
    _ready(db)
    return db, _client(db)


def test_business_timezone_is_asia_karachi():
    assert PGT_BUSINESS_TIMEZONE_NAME == "Asia/Karachi"


@pytest.mark.parametrize(
    "instant, karachi_today, utc_host_today, pakistan_host_today",
    [
        (JUST_BEFORE_KARACHI_MIDNIGHT_UTC, date(2026, 12, 19), date(2026, 12, 19), date(2026, 12, 19)),
        (KARACHI_MIDNIGHT_UTC, date(2026, 12, 20), date(2026, 12, 19), date(2026, 12, 20)),
        (UTC_MIDNIGHT, date(2026, 12, 20), date(2026, 12, 20), date(2026, 12, 20)),
        (datetime(2026, 12, 19, 23, 59, 59, tzinfo=UTC), date(2026, 12, 20), date(2026, 12, 19), date(2026, 12, 20)),
    ],
)
def test_business_date_matches_on_utc_and_pakistan_hosts(
    monkeypatch, instant, karachi_today, utc_host_today, pakistan_host_today
):
    _freeze(monkeypatch, instant)
    assert _host_date(instant, UTC_HOST) == utc_host_today
    assert _host_date(instant, KARACHI) == pakistan_host_today
    assert _today() == karachi_today
    # The business date is the Karachi calendar, including when a UTC host is still on the previous day.
    assert _today() == _host_date(instant, KARACHI)


@pytest.mark.parametrize(
    "instant, expiry, expected",
    [
        (JUST_BEFORE_KARACHI_MIDNIGHT_UTC, date(2026, 12, 19), "within_dates"),
        (KARACHI_MIDNIGHT_UTC, date(2026, 12, 19), "expired"),
        (KARACHI_MIDNIGHT_UTC, date(2026, 12, 20), "within_dates"),
        (UTC_MIDNIGHT, date(2026, 12, 19), "expired"),
        (UTC_MIDNIGHT, date(2026, 12, 20), "within_dates"),
    ],
)
def test_expiry_outcomes_follow_karachi_midnight_on_every_host(monkeypatch, instant, expiry, expected):
    _freeze(monkeypatch, instant)
    assert validity(_doc(expiry), _today()) == expected
    # A UTC host and a Pakistan host evaluating the same instant must agree.
    assert validity(_doc(expiry), _today()) == validity(_doc(expiry), instant.astimezone(KARACHI).date())


def test_portfolio_expiry_matches_on_karachi_midnight_boundary(env, monkeypatch):
    db, client = env
    proposal = _approved_facility_with_evidence(
        db,
        instance="tz-midnight",
        doc_id=uuid.uuid4(),
        expiry_date=date(2026, 12, 19),
        review_status="reviewed",
    )

    _freeze(monkeypatch, JUST_BEFORE_KARACHI_MIDNIGHT_UTC)
    before = _overview(client)
    assert before["classification_local_pilot"]["approved_green"] == "75.00"
    assert before["classification_local_pilot"]["evidence_blocked"] == "0.00"
    assert proposal.status == "approved_local_pilot"

    _freeze(monkeypatch, KARACHI_MIDNIGHT_UTC)
    _assert_evidence_blocked(_overview(client), proposal)


def test_reporting_keeps_utc_generated_at_and_stored_expiry(env, monkeypatch):
    db, client = env
    _freeze(monkeypatch, KARACHI_MIDNIGHT_UTC)
    doc_id = uuid.uuid4()
    proposal = _approved_facility_with_evidence(
        db,
        instance="tz-report-ev",
        doc_id=doc_id,
        expiry_date=date(2026, 12, 19),
    )
    stored = db.query(PgtDocument).filter(PgtDocument.id == doc_id).first()
    expiry_before = stored.expiry_date

    report = client.get(f"{PGT}/portfolio/report", params={"reporting_year": 2025, "currency": "PKR", "amount_basis": "outstanding_financing"}).json()
    generated = datetime.fromisoformat(report["generated_at"])
    assert generated.tzinfo is not None
    assert generated.utcoffset() == timedelta(0)
    assert stored.expiry_date == expiry_before == date(2026, 12, 19)
    assert proposal.status == "approved_local_pilot"
    assert report["classification_local_pilot"]["evidence_blocked"] == "75.00"
    assert report["classification_local_pilot"]["approved_green"] == "0.00"
