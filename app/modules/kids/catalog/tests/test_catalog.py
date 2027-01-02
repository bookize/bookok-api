"""키즈 도서 검색·상세·홈 목록(/api/v1/kids/books). 예스24는 가짜 응답, 데이터는 가짜 값만."""

from typing import Any
from uuid import uuid4

import pytest

from app.core.config import settings
from app.core.errors import UpstreamUnavailable
from app.integrations.yes24 import catalog
from app.integrations.yes24.catalog import SearchPage, Yes24Book
from app.modules.kids.catalog import service
from app.modules.kids.conftest import ISBN_A, ISBN_B, ISBN_MISSING, YES24_BOOKS, auth

URL = "/api/v1/kids/books"


def book(isbn13: str, source: str, **over: Any) -> Yes24Book:
    fields: dict[str, Any] = {
        "isbn13": isbn13,
        "title": f"{isbn13} - 부제",
        "author": "홍길동 글",
        "publisher": "출판사",
        "cover": "https://image.example/c.jpg",
        "link": "https://www.example/b",
        "publish_date": "20261021",
        "source_category": source,
        "star_score": 9.0,
        "pages": 40,
    }
    return Yes24Book(**{**fields, **over})


KIDS = book("9791100000101", "국내도서-어린이")
TODDLER = book("9791100000102", "국내도서>유아>그림책")
TEEN = book("9791100000103", "국내도서-청소년")
ADULT = book("9791100000104", "국내도서-소설/시/희곡")
STUDY = book("9791100000105", "국내도서-외국어>학습")
NO_CATEGORY = book("9791100000106", "")


class Upstream:
    def __init__(self) -> None:
        self.search: list[tuple[str, int, int]] = []
        self.ranking: list[tuple[str, str, int]] = []
        self.down = False
        self.total = 120


@pytest.fixture
def upstream(monkeypatch) -> Upstream:
    calls = Upstream()

    async def search(q, page, page_size=10):
        calls.search.append((q, page, page_size))
        if calls.down:
            raise UpstreamUnavailable("yes24", "down")
        items = [KIDS, ADULT, TODDLER, STUDY, TEEN, NO_CATEGORY]
        return SearchPage(total_count=calls.total, page=page, page_size=page_size, items=items)

    async def ranking(kind, category_id, page_size):
        calls.ranking.append((kind, category_id, page_size))
        return [KIDS, ADULT]

    monkeypatch.setattr(catalog, "search", search)
    monkeypatch.setattr(catalog, "list_ranking", ranking)
    return calls


pytestmark = pytest.mark.usefixtures("kids_cloudsql")


def test_search_returns_kids_categories_only(client, parent, upstream):
    resp = client.get(URL, params={"q": " 공룡 ", "page": 2}, headers=auth(parent))
    assert resp.status_code == 200
    body = resp.json()
    assert [i["isbn13"] for i in body["items"]] == [KIDS.isbn13, TODDLER.isbn13, TEEN.isbn13]
    assert (body["page"], body["hasNext"]) == (2, True)  # 2×50 < 120
    assert "totalResults" not in body
    assert body["items"][0] == {
        "isbn13": KIDS.isbn13,
        "title": KIDS.isbn13,
        "author": "홍길동",
        "publisher": "출판사",
        "coverUrl": "https://image.example/c.jpg",
        "pubDate": "2026-10-21",
        "categoryCode": "CHILD_YA",
        "sourceCategory": "국내도서-어린이",
        "rating": 4.5,
        "pageCount": 40,
        "buyUrl": "https://www.example/b",
    }
    assert upstream.search == [("공룡", 2, 50)]


def test_search_last_page_and_cache(client, parent, upstream):
    upstream.total = 100
    body = client.get(URL, params={"q": "공룡", "page": 2}, headers=auth(parent)).json()
    assert body["hasNext"] is False
    client.get(URL, params={"q": "공룡", "page": 2}, headers=auth(parent))
    assert len(upstream.search) == 1  # 10분 캐시


def test_search_last_allowed_page_has_no_next(client, parent, upstream):
    upstream.total = 2000
    url_params = {"q": "공룡", "page": service.MAX_SEARCH_PAGE}
    assert client.get(URL, params=url_params, headers=auth(parent)).json()["hasNext"] is False


@pytest.mark.parametrize(
    "params", [{}, {"q": "  "}, {"q": "가" * 101}, {"q": "a", "page": 0}, {"q": "a", "page": 21}]
)
def test_search_invalid_input(client, parent, upstream, params):
    resp = client.get(URL, params=params, headers=auth(parent))
    assert resp.status_code == 400
    assert upstream.search == []


def test_search_upstream_down_is_503(client, parent, upstream):
    upstream.down = True
    resp = client.get(URL, params={"q": "공룡"}, headers=auth(parent))
    assert resp.status_code == 503
    assert resp.json() == {"error": "upstream_unavailable"}


def test_detail_kids_book(client, parent, yes24):
    resp = client.get(f"{URL}/{ISBN_A}", headers=auth(parent))
    assert resp.status_code == 200
    body = resp.json()
    assert (body["isbn13"], body["title"], body["author"]) == (ISBN_A, "가짜 그림책", "홍길동")
    assert (body["description"], body["toc"]) == ("", "")


def test_detail_isbn10_is_converted(client, parent, yes24, monkeypatch):
    target = "9788937460586"
    monkeypatch.setitem(
        YES24_BOOKS, target, book(target, "국내도서-어린이", intro="소개", toc="목차")
    )
    body = client.get(f"{URL}/8937460580", headers=auth(parent)).json()
    assert (body["isbn13"], body["description"], body["toc"]) == (target, "소개", "목차")
    assert yes24.lookups == [target]


def test_detail_non_kids_or_missing_is_404(client, parent, yes24):
    for isbn in (ISBN_B, ISBN_MISSING):  # ISBN_B는 소설
        resp = client.get(f"{URL}/{isbn}", headers=auth(parent))
        assert resp.status_code == 404
        assert resp.json() == {"error": "not_found"}
    assert client.get(f"{URL}/123", headers=auth(parent)).status_code == 400


def test_detail_upstream_down_is_503(client, parent, yes24):
    yes24.down = True
    assert client.get(f"{URL}/{ISBN_A}", headers=auth(parent)).status_code == 503


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({}, ("bestseller", "001001016", 20)),
        ({"kind": "new", "age": "toddler"}, ("new", "001001027", 20)),
        ({"age": "age_0_3"}, ("bestseller", "001001027005", 20)),
        ({"age": "age_4_6"}, ("bestseller", "001001027006", 20)),
        ({"age": "grade_1_2"}, ("bestseller", "001001016015", 20)),
        ({"age": "grade_5_6"}, ("bestseller", "001001016017", 20)),
    ],
)
def test_rankings(client, parent, upstream, params, expected):
    resp = client.get(f"{URL}/rankings", params=params, headers=auth(parent))
    assert resp.status_code == 200
    assert [i["isbn13"] for i in resp.json()["items"]] == [KIDS.isbn13]
    client.get(f"{URL}/rankings", params=params, headers=auth(parent))
    assert upstream.ranking == [expected]  # 1시간 캐시


def test_rankings_invalid_kind(client, parent, upstream):
    assert (
        client.get(f"{URL}/rankings", params={"age": "teen"}, headers=auth(parent)).status_code
        == 400
    )


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer expired-or-broken"}])
def test_open_without_login(client, upstream, headers):
    """비로그인 홈·검색·상세(#133). 앱에 남은 만료 토큰이 붙어 와도 막지 않는다."""
    resp = client.get(URL, params={"q": "공룡"}, headers=headers)
    assert resp.status_code == 200
    assert [i["isbn13"] for i in resp.json()["items"]] == [KIDS.isbn13, TODDLER.isbn13, TEEN.isbn13]
    resp = client.get(f"{URL}/rankings", headers=headers)
    assert resp.status_code == 200
    assert [i["isbn13"] for i in resp.json()["items"]] == [KIDS.isbn13]
    resp = client.get(f"{URL}/{ISBN_A}", headers=headers)
    assert resp.status_code == 200
    assert resp.json()["isbn13"] == ISBN_A


def test_app_check_still_enforced_without_login(client, upstream, monkeypatch):
    monkeypatch.setattr(settings, "app_check_mode_kids", "enforce")
    assert client.get(URL, params={"q": "공룡"}).status_code == 401
    assert upstream.search == []


def test_rate_limited_per_ip(client, upstream, monkeypatch):
    monkeypatch.setattr(settings, "trusted_proxy_hops", 1)
    ip = {"X-Forwarded-For": "203.0.113.7"}
    for _ in range(60):
        assert client.get(f"{URL}/rankings", headers=ip).status_code == 200
    # 세 경로가 한도를 나눠 쓰고, 로그인해도 같은 IP의 한도를 쓴다
    resp = client.get(f"{URL}/{ISBN_A}", headers={**ip, **auth(uuid4())})
    assert resp.status_code == 429
    assert resp.json() == {"error": "rate_limited", "reason": "minute"}
    assert 0 < int(resp.headers["Retry-After"]) <= 60
    other = {"X-Forwarded-For": "203.0.113.8"}
    assert client.get(f"{URL}/rankings", headers=other).status_code == 200


def test_to_summary_keeps_set_products():
    s = service.to_summary(book("9791100000107", "국내도서-어린이", title="공룡 전집 10권 세트"))
    assert s.title == "공룡 전집 10권 세트"


def test_disabled_returns_503_before_calling_yes24(client, parent, upstream, monkeypatch):
    monkeypatch.setattr(settings, "kids_cloudsql_enabled", False)
    for url, params in ((URL, {"q": "공룡"}), (f"{URL}/rankings", {}), (f"{URL}/{ISBN_A}", {})):
        resp = client.get(url, params=params, headers=auth(parent))
        assert resp.status_code == 503, url
        assert resp.json() == {"error": "upstream_unavailable"}
    assert upstream.search == []
    assert upstream.ranking == []
