"""세션 토큰: 서명·회원·자녀·만료 검사."""

from uuid import uuid4

import pytest

from app.core.config import settings
from app.core.errors import UpstreamUnavailable
from app.modules.kids.literacy import session
from app.modules.kids.literacy.session import InvalidSession


@pytest.fixture(autouse=True)
def _secret(monkeypatch):
    monkeypatch.setattr(settings, "kids_literacy_session_secret", "test-secret")


def test_round_trip():
    user, passage, nonce, words = uuid4(), uuid4(), uuid4(), [uuid4(), uuid4()]
    token = session.issue(user, 7, passage, nonce, words)
    got = session.verify(token, user, 7)
    assert (got.passage_id, got.nonce, got.word_ids) == (passage, nonce, tuple(words))
    assert got.elapsed_seconds == 0


def test_other_user_child_or_tampered_token_is_rejected():
    user = uuid4()
    token = session.issue(user, 7, uuid4(), uuid4(), [])
    for args in ((token, uuid4(), 7), (token, user, 8), (token.replace("|7|", "|8|"), user, 8)):
        with pytest.raises(InvalidSession):
            session.verify(*args)
    flipped = token[:-1] + ("0" if token[-1] != "0" else "1")
    for bad in ("", "a|b", "a|b|c|d|e|f|g|한글", token + "한", flipped):
        with pytest.raises(InvalidSession):
            session.verify(bad, user, 7)


def test_expired_token_is_rejected(monkeypatch):
    user = uuid4()
    token = session.issue(user, 7, uuid4(), uuid4(), [])
    later = session._now_ms() + (session.SESSION_TTL_SECONDS + 1) * 1000
    monkeypatch.setattr(session, "_now_ms", lambda: later)
    with pytest.raises(InvalidSession):
        session.verify(token, user, 7)


def test_other_secret_is_rejected(monkeypatch):
    user = uuid4()
    token = session.issue(user, 7, uuid4(), uuid4(), [])
    monkeypatch.setattr(settings, "kids_literacy_session_secret", "rotated")
    with pytest.raises(InvalidSession):
        session.verify(token, user, 7)


def test_missing_secret_is_503(monkeypatch):
    monkeypatch.setattr(settings, "kids_literacy_session_secret", None)
    with pytest.raises(UpstreamUnavailable):
        session.issue(uuid4(), 7, uuid4(), uuid4(), [])
