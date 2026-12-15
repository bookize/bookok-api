"""자녀 독서 목표 API. 메모리 SQLite, 가짜 데이터만."""

import asyncio
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from app.modules.kids.conftest import add_child, auth
from app.modules.kids.models import ReadBook

pytestmark = pytest.mark.usefixtures("kids_cloudsql")


def goals_url(child_id: int) -> str:
    return f"/api/v1/kids/children/{child_id}/reading-goals"


GOAL = {"goalType": "weekly", "targetBooks": 3, "startDate": "2026-12-14", "endDate": "2026-12-20"}


def test_create_list_with_read_count(client, parent, memory_db):
    child_id = add_child(client, parent)

    async def seed():
        async with memory_db() as s, s.begin():
            for at in (
                datetime(2026, 12, 13, 14, 59, tzinfo=UTC),  # KST 12-13 23:59: 기간 밖
                datetime(2026, 12, 13, 15, 0, tzinfo=UTC),  # KST 12-14 00:00: 기간 안
                datetime(2026, 12, 20, 14, 59, tzinfo=UTC),  # KST 12-20 23:59: 기간 안
                datetime(2026, 12, 20, 15, 0, tzinfo=UTC),  # KST 12-21: 기간 밖
            ):
                s.add(ReadBook(user_id=parent, child_id=child_id, read_date=at, created_at=at))

    asyncio.run(seed())
    resp = client.post(goals_url(child_id), json=GOAL, headers=auth(parent))
    assert resp.status_code == 201, resp.text
    goal = resp.json()
    assert goal["readCount"] == 2
    assert goal["isActive"] is True
    assert goal["childId"] == child_id

    listed = client.get(goals_url(child_id), headers=auth(parent)).json()["items"]
    assert [g["id"] for g in listed] == [goal["id"]]
    assert listed[0]["readCount"] == 2
    assert client.get(
        goals_url(child_id), params={"active": "false"}, headers=auth(parent)
    ).json() == {"items": []}


@pytest.mark.parametrize(
    "change",
    [
        {"goalType": "yearly"},
        {"targetBooks": 0},
        {"targetBooks": 101},
        {"targetBooks": "3"},
        {"endDate": "2026-12-13"},
        {"endDate": "2026-12-21"},  # 주간은 7일까지
        {"startDate": "20261214"},
    ],
)
def test_create_validation(client, parent, change):
    child_id = add_child(client, parent)
    resp = client.post(goals_url(child_id), json={**GOAL, **change}, headers=auth(parent))
    assert resp.status_code == 400


def test_update_and_delete(client, parent):
    child_id = add_child(client, parent)
    goal_id = client.post(goals_url(child_id), json=GOAL, headers=auth(parent)).json()["id"]
    url = f"/api/v1/kids/reading-goals/{goal_id}"

    resp = client.patch(url, json={"isActive": False, "targetBooks": 5}, headers=auth(parent))
    assert resp.status_code == 200
    assert (resp.json()["isActive"], resp.json()["targetBooks"]) == (False, 5)
    active = client.get(goals_url(child_id), params={"active": "true"}, headers=auth(parent))
    assert active.json() == {"items": []}

    # 기간은 고친 뒤 값으로 검사한다: 주간 목표의 끝을 31일 뒤로 늘리면 400, 월간으로 바꾸면 된다
    too_long = client.patch(url, json={"endDate": "2027-01-13"}, headers=auth(parent))
    assert too_long.status_code == 400
    assert too_long.json() == {"error": "invalid_input", "field": "endDate"}
    monthly = client.patch(
        url, json={"goalType": "monthly", "endDate": "2027-01-13"}, headers=auth(parent)
    )
    assert monthly.status_code == 200

    for payload in ({}, {"targetBooks": None}):
        assert client.patch(url, json=payload, headers=auth(parent)).status_code == 400

    assert client.delete(url, headers=auth(parent)).status_code == 204
    assert client.delete(url, headers=auth(parent)).status_code == 404


def test_other_parent_cannot_touch_goals(client, parent):
    child_id = add_child(client, parent)
    goal_id = client.post(goals_url(child_id), json=GOAL, headers=auth(parent)).json()["id"]
    other = auth(uuid4())
    assert client.get(goals_url(child_id), headers=other).status_code == 404
    assert client.post(goals_url(child_id), json=GOAL, headers=other).status_code == 404
    url = f"/api/v1/kids/reading-goals/{goal_id}"
    assert client.patch(url, json={"targetBooks": 1}, headers=other).status_code == 404
    assert client.delete(url, headers=other).status_code == 404
