"""키즈 자녀 맞춤 추천 API. 메모리 SQLite, 정보나루·예스24는 가짜 응답, 데이터는 가짜 값만."""

import asyncio
from datetime import date
from typing import Any
from uuid import UUID, uuid4

import pytest

from app.core.config import settings
from app.core.dates import today_kst
from app.core.errors import UpstreamUnavailable
from app.integrations.data4library import client as d4l
from app.integrations.yes24 import catalog
from app.integrations.yes24.catalog import SearchPage, Yes24Book
from app.modules.kids.conftest import add_child, auth
from app.modules.kids.models import Child

pytestmark = pytest.mark.usefixtures("kids_cloudsql")


def kids(isbn: str, title: str, category: str = "국내도서>어린이>자연과학", **kw: Any) -> Yes24Book:
    return Yes24Book(
        isbn13=isbn, title=title, cover=kw.pop("cover", "c"), source_category=category, **kw
    )


BOOKS = {
    b.isbn13: b
    for b in [
        kids("9791100000501", "곤충 도감"),
        kids("9791100000502", "나비의 한살이", "국내도서>유아>자연"),  # 나이(8세)에 덜 맞아 뒤로
        kids("9791100000503", "개미 이야기"),
        kids("9791100000504", "곤충 어른 책", "국내도서>자연과학"),  # 키즈 분류 아님
        kids("9791100000505", "곤충 표지 없음", cover=""),
        kids("9791100000506", "곤충과 동물 친구"),  # 두 관심사에 모두 나온다
        kids("9791100000507", "동물원에 간 날"),
    ]
}


def doc(isbn: str, title: str, loans: int = 1, class_nm: str = "") -> dict[str, Any]:
    return {
        "doc": {
            "isbn13": isbn,
            "bookname": title,
            "loan_count": str(loans),
            "class_nm": class_nm,
            "bookImageURL": "https://image.example/x.jpg",
        }
    }


class Upstream:
    def __init__(self) -> None:
        self.d4l: list[tuple[str, dict[str, Any]]] = []
        self.searches: list[tuple[str, int, int]] = []
        self.lookups: list[str] = []
        self.d4l_down = False
        self.yes24_down = False
        self.search_items: list[Yes24Book] = []


@pytest.fixture
def upstream(monkeypatch) -> Upstream:
    up = Upstream()

    async def call(endpoint, params):
        up.d4l.append((endpoint, dict(params)))
        if up.d4l_down:
            raise UpstreamUnavailable("data4library", "down")
        if endpoint == "loanItemSrch" and params["kdc"] == "4":
            docs = [
                doc("9791100000503", "개미 이야기", 50),
                doc("9791100000501", "곤충 도감", 90),
                doc("9791100000506", "곤충과 동물 친구", 70),
                doc("9791100000599", "요리책", 999),  # 관심사 키워드 없음
                doc("9791100000598", "곤충 전집 10권"),  # 세트
            ]
        elif endpoint == "srchBooks" and params["keyword"].startswith("곤충"):
            docs = [
                doc("9791100000502", "나비의 한살이"),
                doc("9791100000504", "곤충 어른 책"),
                doc("9791100000505", "곤충 표지 없음"),
            ]
        elif endpoint == "srchBooks" and params["keyword"].startswith("동물"):
            docs = [
                doc("9791100000506", "곤충과 동물 친구"),
                doc("9791100000507", "동물원에 간 날"),
            ]
        else:
            docs = []
        return {"response": {"docs": docs}}

    async def lookup(isbn13):
        up.lookups.append(isbn13)
        if up.yes24_down:
            raise UpstreamUnavailable("yes24", "down")
        return BOOKS.get(isbn13)

    async def search(q, page, page_size=10):
        up.searches.append((q, page, page_size))
        if up.yes24_down:
            raise UpstreamUnavailable("yes24", "down")
        return SearchPage(
            total_count=len(up.search_items), page=page, page_size=page_size, items=up.search_items
        )

    monkeypatch.setattr(d4l, "call", call)
    monkeypatch.setattr(catalog, "lookup_cached", lookup)
    monkeypatch.setattr(catalog, "search", search)
    return up


def url(child_id: int) -> str:
    return f"/api/v1/kids/children/{child_id}/recommendations"


def set_child(memory_db, child_id: int, **values: Any) -> None:
    async def run():
        async with memory_db() as s:
            child = await s.get(Child, child_id)
            assert child is not None
            for key, value in values.items():
                setattr(child, key, value)
            await s.commit()

    asyncio.run(run())


def eight_years_ago() -> date:
    return date(today_kst().year - 8, 1, 1)  # 오늘 기준 만 8세


def isbns(group: dict[str, Any]) -> list[str]:
    return [b["isbn13"] for b in group["books"]]


def test_interests_from_library_and_yes24(client, parent: UUID, upstream, memory_db):
    child_id = add_child(client, parent)
    set_child(
        memory_db,
        child_id,
        preferred_topics=["insect", "모르는 값", "animal", "insect"],
        birthdate=eight_years_ago(),
    )
    resp = client.get(url(child_id), headers=auth(parent))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["basis"] == "interests"
    insect, animal = body["groups"]
    assert (insect["interestId"], insect["label"]) == ("insect", "곤충")
    # 인기대출(대출순) → 검색 결과, 키즈 분류·표지·세트 아님만, 나이에 맞는 분류(어린이)를 앞으로
    # 506은 곤충 2번째·동물 1번째라 번갈아 배정할 때 동물이 먼저 가져간다(Edge와 같다)
    assert isbns(insect) == ["9791100000501", "9791100000503", "9791100000502"]
    assert insect["books"][0]["coverUrl"] == "c"  # 표지는 예스24(정보나루 bookImageURL 안 씀)
    assert (animal["interestId"], isbns(animal)) == ("animal", ["9791100000506", "9791100000507"])

    loans = [p for e, p in upstream.d4l if e == "loanItemSrch"]
    assert {(p["kdc"], p["from_age"], p["to_age"]) for p in loans} == {("4", 7, 9)}
    assert "9791100000599" not in upstream.lookups  # 관심사 키워드 없는 대출 도서는 보강 안 함
    assert "9791100000598" not in upstream.lookups  # 세트 제외


def test_interests_cached_and_default_age(client, parent, upstream, memory_db):
    child_id = add_child(client, parent)
    set_child(memory_db, child_id, preferred_topics=["insect"])
    client.get(url(child_id), headers=auth(parent))
    calls = len(upstream.d4l)
    client.get(url(child_id), headers=auth(parent))
    assert len(upstream.d4l) == calls  # 정보나루 후보는 6시간 캐시
    loans = [p for e, p in upstream.d4l if e == "loanItemSrch"]
    assert (loans[0]["from_age"], loans[0]["to_age"]) == (5, 7)  # 나이를 모르면 6세


def test_library_down_keeps_empty_groups(client, parent, upstream, memory_db):
    child_id = add_child(client, parent)
    set_child(memory_db, child_id, preferred_topics=["insect", "animal"])
    upstream.d4l_down = True
    resp = client.get(url(child_id), headers=auth(parent))
    assert resp.status_code == 200
    assert [g["books"] for g in resp.json()["groups"]] == [[], []]


def test_yes24_down_is_503(client, parent, upstream, memory_db):
    child_id = add_child(client, parent)
    set_child(memory_db, child_id, preferred_topics=["insect"])
    upstream.yes24_down = True
    resp = client.get(url(child_id), headers=auth(parent))
    assert (resp.status_code, resp.json()) == (503, {"error": "upstream_unavailable"})
    no_topics = add_child(client, parent)
    assert client.get(url(no_topics), headers=auth(parent)).status_code == 503


AGE_ITEMS = [
    kids("9791100000601", "가", sales_point=10, publish_date="20240101"),
    kids("9791100000602", "나", "국내도서>유아", sales_point=30, publish_date="20230101"),
    kids("9791100000603", "어른 책", "국내도서>소설", sales_point=99),
    kids("9791100000604", "그림책 세트 5권", sales_point=50),
    kids("9791100000605", "표지 없음", cover="", sales_point=None, publish_date="20250101"),
]


@pytest.mark.parametrize(
    ("values", "query", "label"),
    [
        ({}, "유아 그림책 베스트셀러", "유아"),
        ({"age_group": "초등저학년"}, "초등 저학년 인기 도서", "초등 저학년"),
        ({"birthdate": date(2000, 1, 1)}, "초등 고학년 인기 도서", "초등 고학년"),
    ],
)
def test_age_based_without_interests(client, parent, upstream, memory_db, values, query, label):
    child_id = add_child(client, parent)
    set_child(memory_db, child_id, preferred_topics=[], gender="남아", **values)
    upstream.search_items = AGE_ITEMS
    body = client.get(url(child_id), headers=auth(parent)).json()
    assert body["basis"] == "age"
    [group] = body["groups"]
    assert (group["interestId"], group["label"]) == (None, label)
    assert isbns(group) == ["9791100000602", "9791100000601", "9791100000605"]  # 판매순
    assert upstream.searches == [(query, 1, 50)]  # 성별은 검색어에 넣지 않는다
    assert upstream.d4l == []


def test_age_based_latest_sort(client, parent, upstream):
    child_id = add_child(client, parent)
    upstream.search_items = AGE_ITEMS
    resp = client.get(url(child_id), params={"sort": "latest"}, headers=auth(parent))
    assert isbns(resp.json()["groups"][0]) == ["9791100000605", "9791100000601", "9791100000602"]


def test_invalid_sort_is_400(client, parent, upstream):
    child_id = add_child(client, parent)
    assert client.get(url(child_id), params={"sort": "x"}, headers=auth(parent)).status_code == 400


def test_other_parent_is_404(client, parent, upstream):
    child_id = add_child(client, parent)
    resp = client.get(url(child_id), headers=auth(uuid4()))
    assert (resp.status_code, resp.json()) == (404, {"error": "not_found"})
    assert upstream.searches == []


def test_rate_limited(client, upstream):
    user = uuid4()
    child_id = add_child(client, user)
    for _ in range(30):
        assert client.get(url(child_id), headers=auth(user)).status_code == 200
    assert client.get(url(child_id), headers=auth(user)).status_code == 429


def test_disabled_is_503(client, parent, upstream, monkeypatch):
    monkeypatch.setattr(settings, "kids_cloudsql_enabled", False)
    assert client.get(url(1), headers=auth(parent)).status_code == 503
    assert upstream.searches == []
