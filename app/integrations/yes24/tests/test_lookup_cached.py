"""lookup_cached: 도서 상세와 독서 기록이 함께 쓰는 6시간 메모리 캐시."""

import asyncio

import pytest

from app.core.errors import UpstreamUnavailable
from app.integrations.yes24 import catalog
from app.integrations.yes24.catalog import Yes24Book
from app.integrations.yes24.display import clean_author, display_title

ISBN = "9791141691370"


@pytest.fixture(autouse=True)
def clean_cache():
    catalog.clear_cache()
    yield
    catalog.clear_cache()


def fake_lookup(monkeypatch, result):
    calls = []

    async def lookup(isbn13):
        calls.append(isbn13)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(catalog, "lookup", lookup)
    return calls


def test_found_book_is_cached(monkeypatch) -> None:
    calls = fake_lookup(monkeypatch, Yes24Book(isbn13=ISBN, title="책"))
    first = asyncio.run(catalog.lookup_cached(ISBN))
    second = asyncio.run(catalog.lookup_cached(ISBN))
    assert first is second
    assert calls == [ISBN]


def test_missing_book_and_failure_are_not_cached(monkeypatch) -> None:
    calls = fake_lookup(monkeypatch, None)
    assert asyncio.run(catalog.lookup_cached(ISBN)) is None
    assert asyncio.run(catalog.lookup_cached(ISBN)) is None
    assert calls == [ISBN, ISBN]

    calls = fake_lookup(monkeypatch, UpstreamUnavailable("yes24"))
    for _ in range(2):
        with pytest.raises(UpstreamUnavailable):
            asyncio.run(catalog.lookup_cached(ISBN))
    assert calls == [ISBN, ISBN]


def test_clear_cache_forces_a_new_lookup(monkeypatch) -> None:
    calls = fake_lookup(monkeypatch, Yes24Book(isbn13=ISBN, title="책"))
    asyncio.run(catalog.lookup_cached(ISBN))
    catalog.clear_cache()
    asyncio.run(catalog.lookup_cached(ISBN))
    assert calls == [ISBN, ISBN]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("홍길동 지음 / 김철수 옮김", "홍길동"),
        ("홍길동 (지은이)", "홍길동"),
        ("", "저자 미상"),
    ],
)
def test_clean_author(raw, expected) -> None:
    assert clean_author(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("제목 - 부제", "제목"), ("제목", "제목"), ("", "제목 없음"), (" - 부제", " - 부제")],
)
def test_display_title(raw, expected) -> None:
    assert display_title(raw) == expected
