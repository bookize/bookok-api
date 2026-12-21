"""문해력 진단 API(/api/v1/kids/children/{child_id}/literacy/*). 메모리 SQLite, 가짜 데이터만.

예스24 검색과 AI는 가짜 응답이다. 지문·문항은 테스트용으로 만든다.
"""

import asyncio
from collections.abc import Iterator
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from app.core.books import Book
from app.core.config import settings
from app.core.errors import UpstreamUnavailable
from app.integrations.llm import client as llm
from app.integrations.yes24 import catalog
from app.integrations.yes24.catalog import SearchPage, Yes24Book
from app.modules.kids.conftest import YES24_BOOKS, add_child, auth
from app.modules.kids.literacy import scoring
from app.modules.kids.models import (
    LiteracyAssessment,
    LiteracyItemResponse,
    LiteracyPassage,
    LiteracyQuestion,
    ReadBook,
)

pytestmark = pytest.mark.usefixtures("kids_cloudsql")

AREAS = scoring.QUESTION_AREAS
KIDS_BOOK = "9791100000201"
READ_BOOK = "9791100000202"
ADULT_BOOK = "9791100000203"
SET_BOOK = "9791100000204"
SECOND_KIDS = "9791100000205"


def base(child_id: int) -> str:
    return f"/api/v1/kids/children/{child_id}/literacy"


class Content:
    """테스트 지문·문항 id. 문항 정답은 모두 원본 0번 보기다."""

    def __init__(self) -> None:
        self.passage_g2 = uuid4()  # 지문 문항 4영역 + 낱말 6개(낱말 모드)
        self.passage_g1 = uuid4()  # 지문 문항 4영역, 낱말 없음
        self.passage_g3 = uuid4()  # 영역이 모자람
        self.questions: dict[UUID, dict[str, Any]] = {}


def _q(content: Content, **fields: Any) -> LiteracyQuestion:
    qid = uuid4()
    content.questions[qid] = fields
    return LiteracyQuestion(
        id=qid,
        options=["정답", "오답1", "오답2", "오답3"],
        correct_answer=0,
        explanation="해설",
        **fields,
    )


@pytest.fixture
def content(memory_db, monkeypatch) -> Content:
    monkeypatch.setattr(settings, "kids_literacy_session_secret", "test-secret")
    c = Content()
    rows: list[Any] = []
    for pid, grade in ((c.passage_g2, 2), (c.passage_g1, 1), (c.passage_g3, 3)):
        rows.append(
            LiteracyPassage(
                id=pid,
                title=f"{grade}학년 지문",
                content="옛날 옛적에",
                grade_level=grade,
                genre="동화",
                interest_tags=["동물"],
                word_count=135,
                char_count=400,
            )
        )
    for pid in (c.passage_g2, c.passage_g1):
        for order, area in enumerate(AREAS):
            rows.append(
                _q(
                    c,
                    passage_id=pid,
                    area=area,
                    question=f"{area}?",
                    evidence="근거",
                    item_order=order,
                )
            )
    rows.append(_q(c, passage_id=c.passage_g3, area="factual", question="?", evidence="근거"))
    for qtype in scoring.WORD_QUESTION_TYPES:
        rows.append(
            _q(
                c,
                passage_id=None,
                area="vocabulary",
                question=f"{qtype}?",
                question_type=qtype,
                grade_level=2,
            )
        )

    async def seed():
        async with memory_db() as s:
            s.add_all(rows)
            await s.commit()

    asyncio.run(seed())
    return c


class Upstream:
    def __init__(self) -> None:
        self.searches: list[str] = []
        self.llm_messages: list[Any] = []
        self.llm_text: str | None = "### 📊 {아이}의 총평\n" + "좋아요. " * 30
        self.yes24_down = False


@pytest.fixture
def upstream(monkeypatch) -> Iterator[Upstream]:
    up = Upstream()
    books = [
        Yes24Book(isbn13=ADULT_BOOK, title="어른 책", cover="c", source_category="국내도서-소설"),
        Yes24Book(
            isbn13=SET_BOOK, title="동화 전집 10권", cover="c", source_category="국내도서-어린이"
        ),
        Yes24Book(isbn13=READ_BOOK, title="읽은 책", cover="c", source_category="국내도서-어린이"),
        Yes24Book(
            isbn13=KIDS_BOOK,
            title="처방 책 - 부제",
            author="홍길동 글",
            cover="c",
            link="https://b",
            star_score=9,
            source_category="국내도서-어린이",
        ),
        Yes24Book(isbn13=SECOND_KIDS, title="둘째 책", cover="", source_category="국내도서-유아"),
    ]
    for b in books:
        YES24_BOOKS[b.isbn13] = b

    async def search(q, page, page_size=10):
        up.searches.append(q)
        if up.yes24_down:
            raise UpstreamUnavailable("yes24", "down")
        return SearchPage(total_count=len(books), page=page, page_size=page_size, items=books)

    async def chat_text(messages, **kwargs):
        up.llm_messages.append((messages, kwargs))
        if up.llm_text is None:
            raise UpstreamUnavailable("llm", "down")
        return up.llm_text

    monkeypatch.setattr(catalog, "search", search)
    monkeypatch.setattr(llm, "chat_text", chat_text)
    yield up
    for b in books:
        YES24_BOOKS.pop(b.isbn13, None)


def start(client, parent, child_id, grade=2):
    return client.post(
        f"{base(child_id)}/sessions", json={"gradeLevel": grade}, headers=auth(parent)
    )


def test_full_flow_word_mode(client, parent, content, upstream, memory_db):
    child_id = add_child(client, parent, "다온")
    resp = start(client, parent, child_id)
    assert resp.status_code == 201, resp.text
    body = resp.json()
    token = body["sessionToken"]
    assert body["passage"]["id"] == str(content.passage_g2)
    assert (body["passage"]["gradeLabel"], body["passage"]["normWpm"]) == ("초등 2학년", 135)
    # 낱말 모드: 지문 어휘 문항은 내지 않는다. 정답·해설은 주지 않는다
    assert [q["area"] for q in body["questions"]] == ["factual", "inferential", "critical"]
    assert len(body["wordQuestions"]) == 6
    assert all(set(q) == {"id", "area", "question", "options"} for q in body["questions"])
    assert "correctAnswer" not in body["wordQuestions"][0]

    # 낱말 문항: 첫 답만 인정
    words = body["wordQuestions"]
    first = words[0]
    right = first["options"].index("정답")
    check = client.post(
        f"{base(child_id)}/word-answers",
        headers=auth(parent),
        json={"sessionToken": token, "questionId": first["id"], "selected": right},
    )
    assert check.status_code == 200
    assert check.json() == {
        "questionId": first["id"],
        "selected": right,
        "isCorrect": True,
        "correctAnswer": right,
        "explanation": "해설",
    }
    again = client.post(
        f"{base(child_id)}/word-answers",
        headers=auth(parent),
        json={"sessionToken": token, "questionId": first["id"], "selected": (right + 1) % 4},
    )
    assert again.json()["selected"] == right  # 바꾼 답은 무시

    # 지문 문항: 사실적 이해만 틀린다. 낱말은 첫 문항만 답했다(나머지 오답)
    answers = []
    for q in body["questions"]:
        idx = q["options"].index("정답")
        answers.append(
            {
                "questionId": q["id"],
                "selected": idx if q["area"] != "factual" else (idx + 1) % 4,
                "timeSpentSec": 5,
            }
        )
    sub = client.post(
        f"{base(child_id)}/assessments",
        headers=auth(parent),
        json={"sessionToken": token, "readingTimeSeconds": 600, "answers": answers},
    )
    assert sub.status_code == 201, sub.text
    a = sub.json()
    assert (a["scoreVocabulary"], a["scoreFactual"], a["scoreInferential"], a["scoreCritical"]) == (
        17,
        0,
        100,
        100,
    )
    assert a["totalBliScore"] == 54
    assert (a["weakestArea"], a["strengthArea"]) == ("factual", "inferential")
    assert a["bliTier"] == "새싹 독서가 Lv.2"
    assert a["readingTimeSeconds"] == 5  # 서버 경과 시간(0초)보다 길게 보낼 수 없다(최소 5초)
    assert a["fluencyReason"] == "too_fast"
    assert a["aiDiagnosisSummary"].startswith("### 📊 다온의 총평")
    assert len(a["answers"]) == 9
    assert a["prescribedKeywords"] == ["초등 저학년 과학 동화", "초등 저학년 지식 그림책"]
    # 검색 순서대로, 어른 책·세트·표지 없는 책은 뺀다
    assert [b["isbn13"] for b in a["prescribedBooks"]] == [READ_BOOK, KIDS_BOOK]
    book = a["prescribedBooks"][1]
    assert (book["title"], book["author"], book["rating"], book["buyUrl"]) == (
        "처방 책",
        "홍길동",
        4.5,
        "https://b",
    )
    assert book["prescriptionArea"] == "사실적 이해"
    # AI에는 이름을 보내지 않는다
    assert "다온" not in str(upstream.llm_messages)

    # 같은 세션은 한 번만
    dup = client.post(
        f"{base(child_id)}/assessments",
        headers=auth(parent),
        json={"sessionToken": token, "readingTimeSeconds": 60, "answers": answers},
    )
    assert dup.status_code == 409
    assert dup.json() == {"error": "already_submitted"}

    async def stored():
        async with memory_db() as s:
            row = (await s.execute(select(LiteracyAssessment))).scalar_one()
            logs = (await s.execute(select(LiteracyItemResponse))).scalars()
            return row, list(logs)

    row, logs = asyncio.run(stored())
    assert row.prescribed_isbns == [READ_BOOK, KIDS_BOOK]  # 책 정보는 저장하지 않는다
    assert row.passage_snapshot["title"] == "2학년 지문"
    assert len(logs) == 9
    assert {log.question_type for log in logs} >= {"passage", "cloze"}

    # 이력
    hist = client.get(f"{base(child_id)}/assessments", headers=auth(parent)).json()
    assert [i["id"] for i in hist["items"]] == [a["id"]]
    assert hist["items"][0]["prescribedBooks"][1]["title"] == "처방 책"
    assert hist["nextCursor"] is None

    # 학년에 지문이 하나뿐이면 방금 푼 지문이라도 다시 낸다
    assert start(client, parent, child_id).json()["passage"]["id"] == str(content.passage_g2)


def test_read_books_are_excluded_from_prescriptions(client, parent, content, upstream, memory_db):
    child_id = add_child(client, parent)

    async def mark_read():
        async with memory_db() as s:
            book = Book(isbn13=READ_BOOK, category_code="CHILD_YA")
            s.add(book)
            await s.flush()
            s.add(ReadBook(user_id=parent, child_id=child_id, book_id=book.id))
            await s.commit()

    asyncio.run(mark_read())
    body = start(client, parent, child_id, grade=1).json()
    sub = client.post(
        f"{base(child_id)}/assessments",
        headers=auth(parent),
        json={"sessionToken": body["sessionToken"], "readingTimeSeconds": 30, "answers": []},
    )
    assert sub.status_code == 201
    a = sub.json()
    assert [b["isbn13"] for b in a["prescribedBooks"]] == [KIDS_BOOK]
    assert a["weakestArea"] == "balanced"  # 전부 미응답 → 0점, 차이 없음
    assert body["wordQuestions"] == []
    assert len(a["answers"]) == 4  # 낱말 없이 지문 어휘 문항


def test_ai_and_yes24_failures_fall_back(client, parent, content, upstream):
    upstream.llm_text = None
    upstream.yes24_down = True
    child_id = add_child(client, parent, "다온")
    body = start(client, parent, child_id).json()
    a = client.post(
        f"{base(child_id)}/assessments",
        headers=auth(parent),
        json={"sessionToken": body["sessionToken"], "readingTimeSeconds": 30, "answers": []},
    ).json()
    assert a["aiDiagnosisSummary"].startswith("### 다온의 문해력 점검 결과 (초등 2학년)")
    assert "0문항**을 맞혔어요" in a["aiDiagnosisSummary"]
    assert a["prescribedBooks"] == []


def test_short_ai_text_uses_template(client, parent, content, upstream):
    upstream.llm_text = "짧음"
    child_id = add_child(client, parent)
    body = start(client, parent, child_id).json()
    a = client.post(
        f"{base(child_id)}/assessments",
        headers=auth(parent),
        json={"sessionToken": body["sessionToken"], "readingTimeSeconds": 30, "answers": []},
    ).json()
    assert a["aiDiagnosisSummary"].startswith("### 가의 문해력 점검 결과")


def test_start_errors(client, parent, content, upstream):
    child_id = add_child(client, parent)
    assert start(client, parent, child_id, grade=3).json() == {"error": "questions_not_ready"}
    assert start(client, parent, child_id, grade=4).status_code == 404
    assert start(client, parent, child_id, grade=4).json() == {"error": "passage_not_found"}
    assert start(client, parent, child_id, grade=7).status_code == 400
    other = start(client, uuid4(), child_id)
    assert (other.status_code, other.json()) == (404, {"error": "not_found"})


def test_session_is_bound_to_child_and_word_ids(client, parent, content, upstream):
    child_a = add_child(client, parent, "가")
    child_b = add_child(client, parent, "나")
    body = start(client, parent, child_a).json()
    token = body["sessionToken"]
    word_id = body["wordQuestions"][0]["id"]
    passage_q = body["questions"][0]["id"]
    for child_id, qid in ((child_b, word_id), (child_a, passage_q), (child_a, str(uuid4()))):
        resp = client.post(
            f"{base(child_id)}/word-answers",
            headers=auth(parent),
            json={"sessionToken": token, "questionId": qid, "selected": 0},
        )
        assert resp.json() == {"error": "invalid_session"}, (child_id, qid)
    resp = client.post(
        f"{base(child_b)}/assessments",
        headers=auth(parent),
        json={"sessionToken": token, "readingTimeSeconds": 30, "answers": []},
    )
    assert (resp.status_code, resp.json()) == (400, {"error": "invalid_session"})
    resp = client.post(
        f"{base(child_a)}/assessments",
        headers=auth(uuid4()),
        json={"sessionToken": token, "readingTimeSeconds": 30, "answers": []},
    )
    assert resp.status_code == 400  # 다른 회원의 토큰


def test_history_pagination_and_other_parent(client, parent, content, upstream):
    child_id = add_child(client, parent)
    for grade in (1, 2, 1):
        body = start(client, parent, child_id, grade=grade).json()
        client.post(
            f"{base(child_id)}/assessments",
            headers=auth(parent),
            json={"sessionToken": body["sessionToken"], "readingTimeSeconds": 30, "answers": []},
        )
    page = client.get(
        f"{base(child_id)}/assessments", params={"limit": 2}, headers=auth(parent)
    ).json()
    assert len(page["items"]) == 2
    rest = client.get(
        f"{base(child_id)}/assessments",
        params={"limit": 2, "cursor": page["nextCursor"]},
        headers=auth(parent),
    )
    assert len(rest.json()["items"]) == 1
    assert rest.json()["nextCursor"] is None
    bad = client.get(f"{base(child_id)}/assessments", params={"cursor": "x"}, headers=auth(parent))
    assert bad.status_code == 400
    assert client.get(f"{base(child_id)}/assessments", headers=auth(uuid4())).status_code == 404


def test_missing_secret_is_503(client, parent, content, upstream, monkeypatch):
    child_id = add_child(client, parent)
    monkeypatch.setattr(settings, "kids_literacy_session_secret", None)
    resp = start(client, parent, child_id)
    assert (resp.status_code, resp.json()) == (503, {"error": "upstream_unavailable"})


def test_disabled_is_503(client, parent, monkeypatch):
    monkeypatch.setattr(settings, "kids_cloudsql_enabled", False)
    for method, path, kwargs in (
        ("post", "/sessions", {"json": {"gradeLevel": 2}}),
        ("post", "/word-answers", {"json": {}}),
        ("post", "/assessments", {"json": {}}),
        ("get", "/assessments", {}),
    ):
        resp = client.request(method, f"{base(1)}{path}", headers=auth(parent), **kwargs)
        assert resp.status_code == 503, path
