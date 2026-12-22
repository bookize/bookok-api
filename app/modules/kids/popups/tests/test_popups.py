"""첫 화면 팝업 API. 메모리 SQLite, 가짜 데이터만."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from app.modules.kids.conftest import auth
from app.modules.kids.models import Popup

pytestmark = pytest.mark.usefixtures("kids_cloudsql")
URL = "/api/v1/kids/popups/current"


def add(memory_db, **values) -> None:
    async def run() -> None:
        async with memory_db() as session, session.begin():
            session.add(Popup(**values))

    asyncio.run(run())


def test_no_popup(client, parent):
    assert client.get(URL, headers=auth(parent)).json() == {"popup": None}


def test_latest_active_unexpired_popup(client, parent, memory_db):
    now = datetime.now(UTC)
    add(memory_db, title="옛 팝업", created_at=now - timedelta(days=3))
    add(
        memory_db,
        title="새 팝업",
        content="내용",
        link_url="https://bookok.kr/event",
        expires_at=now + timedelta(days=1),
        created_at=now - timedelta(days=2),
    )
    add(memory_db, title="꺼진 팝업", is_active=False, created_at=now - timedelta(days=1))
    add(memory_db, title="만료", expires_at=now - timedelta(hours=1), created_at=now)

    popup = client.get(URL, headers=auth(parent)).json()["popup"]
    assert popup["title"] == "새 팝업"
    assert popup["content"] == "내용"
    assert popup["linkUrl"] == "https://bookok.kr/event"
    assert popup["imageUrl"] is None
    assert popup["expiresAt"] is not None
