"""자녀 API의 Cloud SQL 경로(`KIDS_CLOUDSQL_ENABLED`, #50): 추가·조회·수정·삭제, 한도, 동의 기록.

메모리 SQLite. 역할·RLS·연쇄 삭제는 tests/postgres/test_kids_api.py. 데이터는 가짜 값만 쓴다.
"""

import asyncio
from datetime import date
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.core.config import settings
from app.modules.kids import supabase
from app.modules.kids.children import schemas
from app.modules.kids.children.schemas import MAX_CHILDREN, age_group_for
from app.modules.kids.conftest import add_child, auth
from app.modules.kids.models import Child, GuardianConsent

URL = "/api/v1/kids/children"


@pytest.mark.parametrize(
    ("born", "expected"),
    [
        (date(2026, 1, 1), "영아"),
        (date(2022, 12, 31), "영아"),
        (date(2021, 1, 1), "유아"),
        (date(2019, 6, 1), "유아"),
        (date(2018, 1, 1), "초등저학년"),
        (date(2016, 1, 1), "초등저학년"),
        (date(2015, 1, 1), "초등고학년"),
        (date(2013, 1, 1), "초등고학년"),
        (date(2012, 1, 1), None),
        (date(2027, 1, 1), None),
        (None, None),
    ],
)
def test_age_group_for_uses_year_difference(born, expected):
    assert age_group_for(born, today=date(2026, 12, 15)) == expected


def test_new_routes_return_503_when_disabled(auth_settings, memory_db, client, parent):
    assert settings.kids_cloudsql_enabled is False
    body = {"name": "가", "guardianConsentVersion": "v1"}
    for method, url, kwargs in (
        ("post", URL, {"json": body}),
        ("delete", f"{URL}/1", {}),
        ("get", f"{URL}/1/read-books", {}),
        ("get", f"{URL}/1/read-books/summary", {}),
        ("get", f"{URL}/1/reading-goals", {}),
        ("get", "/api/v1/kids/scraps", {}),
        ("put", "/api/v1/kids/scraps/9791100000011", {}),
        ("get", "/api/v1/kids/books/9791100000011/reviews", {}),
    ):
        resp = client.request(method, url, headers=auth(parent), **kwargs)
        assert resp.status_code == 503, (method, url)
        assert resp.json() == {"error": "upstream_unavailable"}


def test_supabase_mode_patch_only_allows_name_and_nickname(
    auth_settings, memory_db, client, parent, monkeypatch
):
    """Cloud SQL 전환 전에는 Supabase 경로를 넓히지 않는다(연결 전에 503)."""

    def fail():
        raise AssertionError("Supabase에 연결하면 안 된다")

    monkeypatch.setattr(supabase, "get_kids_sessionmaker", fail)
    monkeypatch.setattr(settings, "kids_supabase_enabled", True)
    resp = client.patch(f"{URL}/1", json={"birthdate": "2020-01-01"}, headers=auth(parent))
    assert resp.status_code == 503


def test_cloudsql_mode_does_not_touch_supabase(kids_cloudsql, client, parent, monkeypatch):
    def fail():
        raise AssertionError("Supabase에 연결하면 안 된다")

    monkeypatch.setattr(supabase, "get_kids_sessionmaker", fail)
    monkeypatch.setattr(settings, "kids_supabase_enabled", True)
    assert client.get(URL, headers=auth(parent)).json() == []


def test_create_list_and_consent(kids_cloudsql, client, parent, memory_db):
    resp = client.post(
        URL,
        json={
            "name": " 별이 ",
            "birthdate": "2019-03-01",
            "gender": "여아",
            "preferredTopics": ["공룡", "우주"],
            "guardianConsentVersion": "kids-guardian-2026-12",
        },
        headers=auth(parent),
    )
    assert resp.status_code == 201
    child = resp.json()
    assert child["name"] == "별이"
    assert child["gender"] == "여아"
    assert child["preferredTopics"] == ["공룡", "우주"]
    assert child["ageGroup"] == age_group_for(date(2019, 3, 1))
    assert child["nickname"] is None

    listed = client.get(URL, headers=auth(parent)).json()
    assert [c["id"] for c in listed] == [child["id"]]
    assert client.get(URL, headers=auth(uuid4())).json() == []

    async def consents():
        async with memory_db() as s:
            return (
                await s.execute(select(GuardianConsent.child_id, GuardianConsent.version))
            ).all()

    assert asyncio.run(consents()) == [(child["id"], "kids-guardian-2026-12")]


def test_create_keeps_chosen_age_group(kids_cloudsql, client, parent):
    resp = client.post(
        URL,
        json={
            "name": "가",
            "birthdate": "2019-03-01",
            "ageGroup": "초등저학년",
            "guardianConsentVersion": "v1",
        },
        headers=auth(parent),
    )
    assert resp.json()["ageGroup"] == "초등저학년"


@pytest.mark.parametrize(
    "payload",
    [
        {"name": "가"},  # 동의 버전 없음
        {"name": " ", "guardianConsentVersion": "v1"},
        {"name": "가", "guardianConsentVersion": "  "},
        {"name": "가", "guardianConsentVersion": "v1", "gender": "male"},
        {"name": "가", "guardianConsentVersion": "v1", "ageGroup": "중학생"},
        {"name": "가", "guardianConsentVersion": "v1", "birthdate": "2999-01-01"},
        {"name": "가", "guardianConsentVersion": "v1", "birthdate": 20200101},
        {"name": "가", "guardianConsentVersion": "v1", "preferredTopics": ["a", "b", "c", "d"]},
    ],
)
def test_create_validation(kids_cloudsql, client, parent, payload):
    resp = client.post(URL, json=payload, headers=auth(parent))
    assert resp.status_code == 400
    assert resp.json()["error"] == "invalid_input"


def test_child_limit(kids_cloudsql, client, parent):
    for i in range(MAX_CHILDREN):
        add_child(client, parent, f"아이{i}")
    resp = client.post(
        URL, json={"name": "하나 더", "guardianConsentVersion": "v1"}, headers=auth(parent)
    )
    assert resp.status_code == 409
    assert resp.json() == {"error": "child_limit_reached"}
    add_child(client, uuid4())  # 다른 부모는 따로 센다


def test_update_fields_and_clear(kids_cloudsql, client, parent):
    child_id = add_child(client, parent)
    resp = client.patch(
        f"{URL}/{child_id}",
        json={"birthdate": "2016-05-05", "gender": "남아", "preferredTopics": ["동물"]},
        headers=auth(parent),
    )
    assert resp.status_code == 200
    body = resp.json()
    assert (body["birthdate"], body["gender"], body["preferredTopics"]) == (
        "2016-05-05",
        "남아",
        ["동물"],
    )
    assert body["ageGroup"] == age_group_for(date(2016, 5, 5))  # 저장된 값이 없으면 계산

    resp = client.patch(
        f"{URL}/{child_id}", json={"ageGroup": "유아", "gender": None}, headers=auth(parent)
    )
    assert (resp.json()["ageGroup"], resp.json()["gender"]) == ("유아", None)
    assert resp.json()["name"] == "가"


@pytest.mark.parametrize("payload", [{}, {"name": None}, {"nickname": None}, {"gender": "x"}])
def test_update_validation(kids_cloudsql, client, parent, payload):
    child_id = add_child(client, parent)
    assert client.patch(f"{URL}/{child_id}", json=payload, headers=auth(parent)).status_code == 400


def test_update_and_delete_other_parents_child_is_404(kids_cloudsql, client, parent, memory_db):
    child_id = add_child(client, parent)
    other = uuid4()
    resp = client.patch(f"{URL}/{child_id}", json={"name": "x"}, headers=auth(other))
    assert resp.status_code == 404
    assert resp.json() == {"error": "not_found"}
    assert client.delete(f"{URL}/{child_id}", headers=auth(other)).status_code == 404
    assert client.delete(f"{URL}/999", headers=auth(parent)).status_code == 404

    assert client.delete(f"{URL}/{child_id}", headers=auth(parent)).status_code == 204
    assert client.get(URL, headers=auth(parent)).json() == []

    async def count():
        async with memory_db() as s:
            return (await s.execute(select(func.count()).select_from(Child))).scalar_one()

    assert asyncio.run(count()) == 0


def _stored_age_group(memory_db, child_id: int) -> str | None:
    async def read():
        async with memory_db() as s:
            stmt = select(Child.age_group).where(Child.id == child_id)
            return (await s.execute(stmt)).scalar_one()

    return asyncio.run(read())


def test_computed_age_group_is_not_stored_and_follows_the_year(
    kids_cloudsql, client, parent, memory_db, monkeypatch
):
    """부모가 고르지 않은 연령 구분은 저장하지 않아, 해가 바뀌면 응답도 바뀐다."""
    monkeypatch.setattr(schemas, "today_kst", lambda: date(2026, 12, 15))
    resp = client.post(
        URL,
        json={"name": "가", "birthdate": "2019-03-01", "guardianConsentVersion": "v1"},
        headers=auth(parent),
    )
    child_id = resp.json()["id"]
    assert resp.json()["ageGroup"] == "유아"  # 2026 - 2019 = 7
    assert _stored_age_group(memory_db, child_id) is None

    monkeypatch.setattr(schemas, "today_kst", lambda: date(2027, 1, 2))
    assert client.get(URL, headers=auth(parent)).json()[0]["ageGroup"] == "초등저학년"


def test_birthdate_change_resets_stored_age_group(kids_cloudsql, client, parent, memory_db):
    resp = client.post(
        URL,
        json={
            "name": "가",
            "birthdate": "2019-03-01",
            "ageGroup": "초등저학년",
            "guardianConsentVersion": "v1",
        },
        headers=auth(parent),
    )
    child_id = resp.json()["id"]
    assert _stored_age_group(memory_db, child_id) == "초등저학년"

    # 생년월일만 고치면 예전 선택을 비우고 새 생년월일로 계산한다
    resp = client.patch(f"{URL}/{child_id}", json={"birthdate": "2024-01-01"}, headers=auth(parent))
    assert resp.json()["ageGroup"] == age_group_for(date(2024, 1, 1))
    assert _stored_age_group(memory_db, child_id) is None

    # 함께 보내면 고른 값이 남는다
    resp = client.patch(
        f"{URL}/{child_id}",
        json={"birthdate": "2016-01-01", "ageGroup": "초등고학년"},
        headers=auth(parent),
    )
    assert resp.json()["ageGroup"] == "초등고학년"
    assert _stored_age_group(memory_db, child_id) == "초등고학년"
