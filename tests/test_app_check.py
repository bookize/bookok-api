"""App Check 검증과 모드(app/core/app_check.py). 테스트 키로 서명한 토큰만 쓴다."""

import asyncio
import logging
import time

import pytest

from app.core import app_check
from app.core.config import settings
from app.core.errors import AppCheckRequired, AppNotAllowed
from tests.auth_tokens import ADULT_APP_ID, KIDS_APP_ID, WEB_APP_ID, app_check_token

pytestmark = pytest.mark.usefixtures("auth_settings")
KIDS_ONLY: frozenset[app_check.AppKind] = frozenset({"kids", "web"})


def classify(token):
    return asyncio.run(app_check.classify(token))


def test_valid_token_returns_app_id():
    assert asyncio.run(app_check.verify_app_check(app_check_token(KIDS_APP_ID))) == KIDS_APP_ID


@pytest.mark.parametrize(
    ("token", "expected"),
    [
        (app_check_token(KIDS_APP_ID), "kids"),
        (app_check_token(WEB_APP_ID), "web"),
        (app_check_token(ADULT_APP_ID), "adult"),
        (app_check_token("1:123456789012:ios:other"), "unknown"),
        (None, "missing"),
        ("", "missing"),
        ("not-a-jwt", "invalid"),
    ],
)
def test_classify(token, expected):
    assert classify(token) == expected


@pytest.mark.parametrize(
    "kwargs",
    [
        {"aud": ["projects/999"]},
        {"iss": "https://firebaseappcheck.googleapis.com/999"},
        {"exp": int(time.time()) - 3600},
        {"typ": "at+jwt"},
        {"sub": ""},
    ],
    ids=["wrong-aud", "wrong-iss", "expired", "wrong-typ", "empty-sub"],
)
def test_invalid_tokens(kwargs):
    assert classify(app_check_token(KIDS_APP_ID, **kwargs)) == "invalid"


def test_without_project_number_every_token_is_invalid(monkeypatch):
    monkeypatch.setattr(settings, "firebase_project_number", None)
    assert classify(app_check_token(KIDS_APP_ID)) == "invalid"


def check(token, mode):
    asyncio.run(app_check.check_app(token, mode, KIDS_ONLY, "kids"))


def test_off_and_log_modes_never_block(caplog):
    caplog.set_level(logging.INFO, logger="app.app_check")
    for token in [None, "not-a-jwt", app_check_token(ADULT_APP_ID)]:
        check(token, "off")
        check(token, "log")
    assert "app check kids: adult" in caplog.text


def test_enforce_mode():
    check(app_check_token(KIDS_APP_ID), "enforce")
    check(app_check_token(WEB_APP_ID), "enforce")
    with pytest.raises(AppNotAllowed):
        check(app_check_token(ADULT_APP_ID), "enforce")
    with pytest.raises(AppNotAllowed):
        check(app_check_token("1:123456789012:ios:other"), "enforce")
    with pytest.raises(AppCheckRequired):
        check(None, "enforce")
    with pytest.raises(AppCheckRequired):
        check("not-a-jwt", "enforce")
