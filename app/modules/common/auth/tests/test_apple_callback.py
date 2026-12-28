"""키즈 Android Apple 로그인 콜백. Apple이 form_post로 보낸 결과를 앱으로 넘긴다."""

from urllib.parse import parse_qs, urlencode

import pytest
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app, follow_redirects=False)
PREFIX = "intent://apple-callback?"
SUFFIX = "#Intent;scheme=com.bookok.kr;package=com.bookok.kr;end"


def post(body: str | bytes):
    return client.post(
        "/api/v1/auth/apple/callback",
        content=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )


def forwarded(resp) -> dict[str, str]:
    location = resp.headers["location"]
    assert location.startswith(PREFIX)
    assert location.endswith(SUFFIX)
    query = location[len(PREFIX) : -len(SUFFIX)]
    return {k: v[0] for k, v in parse_qs(query, strict_parsing=True).items()}


def test_hands_result_to_app():
    sent = {"state": "s1", "code": "c.0.a+b/c", "id_token": "h.p.s"}
    resp = post(urlencode(sent))

    assert resp.status_code == 303
    assert forwarded(resp) == sent
    assert resp.headers["cache-control"] == "no-store"
    assert resp.headers["referrer-policy"] == "no-referrer"


def test_cancel_reaches_app():
    sent = {"state": "s1", "error": "user_cancelled_authorize"}
    assert forwarded(post(urlencode(sent))) == sent


def test_drops_name_and_email():
    sent = {"state": "s1", "code": "c", "id_token": "t"}
    resp = post(urlencode(sent | {"user": '{"email":"someone@example.com"}'}))
    assert forwarded(resp) == sent
    assert "example.com" not in resp.headers["location"]


def test_values_cannot_change_target_app():
    state = "x&code=evil#Intent;package=evil;end"
    resp = post(urlencode({"state": state, "code": "c"}))
    assert forwarded(resp) == {"state": state, "code": "c"}
    assert resp.headers["location"].count("#") == 1
    assert resp.headers["location"].count(";") == SUFFIX.count(";")


@pytest.mark.parametrize(
    ("body", "field"),
    [
        ("", "state"),
        ("code=c&id_token=t", "state"),
        ("state=&code=c", "state"),
        ("state=s&code=" + "a" * 16_384, "body"),
        (b"state=\xff\xfe", "body"),
        ("state=%FF%FE", "body"),
        ("&".join(f"k{i}=v" for i in range(200)), "body"),
    ],
)
def test_bad_input_is_400(body, field):
    resp = post(body)
    assert resp.status_code == 400
    assert resp.json() == {"error": "invalid_input", "field": field}
