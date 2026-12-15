"""키즈 Cloud SQL API 테스트 공용 픽스처. 데이터는 가짜 값만 쓴다.

메모리 SQLite에 모든 테이블을 만들고 `KIDS_CLOUDSQL_ENABLED`를 켠다. 예스24는 부르지 않고
`YES24_BOOKS`의 가짜 책으로 답한다. 역할·RLS는 tests/postgres/test_kids_api.py가 확인한다.
"""

from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.errors import UpstreamUnavailable
from app.integrations.yes24 import catalog
from app.integrations.yes24.catalog import Yes24Book
from app.main import app
from tests.auth_tokens import supabase_token

ISBN_A = "9791100000011"
ISBN_B = "9791100000028"
ISBN_MISSING = "9791100000035"
YES24_BOOKS = {
    ISBN_A: Yes24Book(
        isbn13=ISBN_A,
        title="가짜 그림책",
        author="홍길동 글",
        cover="https://image.example/a.jpg",
        source_category="국내도서>어린이>그림책",
    ),
    ISBN_B: Yes24Book(isbn13=ISBN_B, title="두 번째 책", source_category="국내도서>소설"),
}


class Yes24Calls:
    def __init__(self) -> None:
        self.lookups: list[str] = []
        self.down = False


@pytest.fixture
def yes24(monkeypatch) -> Yes24Calls:
    calls = Yes24Calls()

    async def lookup(isbn13: str) -> Yes24Book | None:
        calls.lookups.append(isbn13)
        if calls.down:
            raise UpstreamUnavailable("yes24", "down")
        return YES24_BOOKS.get(isbn13)

    monkeypatch.setattr(catalog, "lookup", lookup)
    monkeypatch.setattr(catalog, "lookup_cached", lookup)
    return calls


@pytest.fixture
def kids_cloudsql(auth_settings, memory_db, yes24, monkeypatch) -> None:
    monkeypatch.setattr(settings, "kids_cloudsql_enabled", True)


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)


def auth(user: UUID) -> dict[str, str]:
    return {"Authorization": f"Bearer {supabase_token(str(user))}"}


@pytest.fixture
def parent() -> UUID:
    return uuid4()


def add_child(client: TestClient, user: UUID, name: str = "가") -> int:
    resp = client.post(
        "/api/v1/kids/children",
        json={"name": name, "guardianConsentVersion": "test-v1"},
        headers=auth(user),
    )
    if resp.status_code != 201:
        raise AssertionError(resp.text)
    return resp.json()["id"]
