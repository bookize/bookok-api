"""save_recommendation(): 요청·책 행 저장, 한 트랜잭션, 저장 범위, 고민 원문 비노출.

실제 DB(Neon)에 연결하지 않고 메모리 SQLite(aiosqlite)에서 돌린다. text[]는 SQLite에서 JSON으로
대체되므로 Postgres 고유 동작(ARRAY, 마이그레이션 DDL)은 여기서 검증하지 않는다.
"""

import asyncio
from contextlib import asynccontextmanager
from typing import Literal
from uuid import uuid4

import pytest
from sqlalchemy import Table, UniqueConstraint, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlalchemy.pool import StaticPool

from app.core import db as core_db
from app.core.config import settings
from app.modules.web import db as web_db
from app.modules.web.db import WebBase

from .. import repository
from ..models import RecommendationItem, RecommendationRequest
from ..schemas import Book, Pick, Reason, RecommendRequest, RunMeta

CONCERN = "직장 상사 때문에 너무 힘들어서 퇴사를 고민 중입니다 SECRET-CONCERN"


def req() -> RecommendRequest:
    return RecommendRequest(age_group="30", kdc=["1", "8"], page_range="201-350", concern=CONCERN)


def pick(isbn: str, score: float | None = 0.9) -> Pick:
    book = Book(
        isbn13=isbn,
        title="예스24 제목",
        author="예스24 저자",
        publisher="출판사",
        cover_url="https://image.example/c",
        buy_url="https://www.example/b",
        intro="예스24 소개",
        toc="예스24 목차",
        pages=300,
        loan_count=10,
    )
    return Pick(book=book, score=score)


def reason(isbn: str, kind: Literal["llm", "template"] = "llm") -> Reason:
    return Reason(isbn13=isbn, text=f"{isbn} 추천 이유", type=kind)


def meta(**over) -> RunMeta:
    base = {
        "selection": "embedding",
        "embedding_model": "emb-1",
        "llm_model": "llm-1",
        "latency_ms": 1234,
        "degraded": [],
    }
    base.update(over)
    return RunMeta(**base)


@pytest.fixture
def sessionmaker(monkeypatch):
    """repository가 쓰는 web_db.transaction을 메모리 SQLite로 바꿔 끼운다."""
    engine = core_db.make_engine(
        "sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )

    async def create_all():
        async with engine.begin() as conn:
            await conn.run_sync(WebBase.metadata.create_all)

    asyncio.run(create_all())
    maker = async_sessionmaker(engine, expire_on_commit=False)

    @asynccontextmanager
    async def _tx():
        async with maker() as session, session.begin():
            yield session

    monkeypatch.setattr(web_db, "get_sessionmaker", lambda: maker)
    monkeypatch.setattr(web_db, "transaction", _tx)
    yield maker
    asyncio.run(engine.dispose())


def save(*args):
    return asyncio.run(repository.save_recommendation(*args))


def rows(maker):
    async def go():
        async with maker() as s:
            requests = (await s.execute(select(RecommendationRequest))).scalars().all()
            items = (
                (await s.execute(select(RecommendationItem).order_by(RecommendationItem.rank)))
                .scalars()
                .all()
            )
            return requests, items

    return asyncio.run(go())


def test_saves_request_and_items(sessionmaker):
    rid = uuid4()
    picks = [pick("9780000000001", 0.91), pick("9780000000002", 0.85), pick("9780000000003", 0.7)]
    reasons = [reason(p.book.isbn13) for p in picks]
    save(rid, req(), picks, reasons, meta(degraded=["data4library"]))

    [r], items = rows(sessionmaker)
    assert r.request_id == rid
    assert (r.age_group, r.kdc, r.page_range) == ("30", ["1", "8"], "201-350")
    assert r.concern == CONCERN
    assert (r.selection, r.embedding_model, r.llm_model) == ("embedding", "emb-1", "llm-1")
    assert (r.result_count, r.latency_ms, r.degraded) == (3, 1234, ["data4library"])
    assert r.created_at is not None

    assert [(i.rank, i.isbn, i.score) for i in items] == [
        (1, "9780000000001", 0.91),
        (2, "9780000000002", 0.85),
        (3, "9780000000003", 0.7),
    ]
    assert all(i.request_id == rid for i in items)
    assert items[0].reason == "9780000000001 추천 이유"
    assert items[0].reason_type == "llm"


def test_loan_order_fallback_stores_null_score_and_template_reason(sessionmaker):
    picks = [pick("9780000000001", None)]
    save(
        uuid4(),
        req(),
        picks,
        [reason("9780000000001", "template")],
        meta(selection="loan_order", embedding_model=None, llm_model=None, degraded=["llm_rerank"]),
    )
    [r], [item] = rows(sessionmaker)
    assert (r.selection, r.embedding_model, r.llm_model) == ("loan_order", None, None)
    assert (item.score, item.reason_type) == (None, "template")


def test_llm_rerank_selection_stores_null_embedding_model(sessionmaker):
    picks = [pick("9780000000001", 1.0), pick("9780000000002", 0.7)]
    save(
        uuid4(),
        req(),
        picks,
        [reason("9780000000001", "llm"), reason("9780000000002", "llm")],
        meta(selection="llm_rerank", embedding_model=None, llm_model="gpt-4o-mini"),
    )
    [r], items = rows(sessionmaker)
    assert (r.selection, r.embedding_model, r.llm_model) == ("llm_rerank", None, "gpt-4o-mini")
    assert [i.score for i in items] == [1.0, 0.7]


def test_zero_results_saves_request_only(sessionmaker):
    save(uuid4(), req(), [], [], meta(selection=None, embedding_model=None, llm_model=None))
    [r], items = rows(sessionmaker)
    assert (r.selection, r.result_count) == (None, 0)
    assert items == []


def test_does_not_store_yes24_data_or_embeddings():
    """약관: 예스24 제목·소개·목차·표지와 임베딩 벡터는 저장하지 않는다. 컬럼 목록을 고정한다."""
    assert {c.name for c in RecommendationItem.__table__.columns} == {
        "request_id",
        "rank",
        "isbn",
        "score",
        "reason",
        "reason_type",
    }
    assert {c.name for c in RecommendationRequest.__table__.columns} == {
        "request_id",
        "created_at",
        "age_group",
        "kdc",
        "page_range",
        "concern",
        "selection",
        "embedding_model",
        "llm_model",
        "result_count",
        "latency_ms",
        "degraded",
    }


def test_failure_rolls_back_whole_transaction(sessionmaker):
    """같은 ISBN이 두 번 오면 (request_id, isbn) UNIQUE 위반 → 요청 행도 남지 않는다."""
    dup = [pick("9780000000001"), pick("9780000000001")]
    with pytest.raises(IntegrityError):
        save(uuid4(), req(), dup, [reason("9780000000001")], meta())
    requests, items = rows(sessionmaker)
    assert requests == []
    assert items == []


def test_missing_reason_raises_value_error_and_saves_nothing(sessionmaker):
    """picks와 reasons가 ISBN으로 대응하지 않으면 KeyError가 아니라 원인을 알 수 있는 오류."""
    picks = [pick("9780000000001"), pick("9780000000002")]
    with pytest.raises(ValueError, match="missing reason for rank 2"):
        save(uuid4(), req(), picks, [reason("9780000000001")], meta())
    requests, items = rows(sessionmaker)
    assert requests == []
    assert items == []


def test_db_error_does_not_leak_concern(sessionmaker):
    """같은 request_id를 두 번 저장하면 PK 위반. 예외 문자열에 고민 원문이 없어야 한다."""
    rid = uuid4()
    save(rid, req(), [], [], meta(selection=None))
    with pytest.raises(IntegrityError) as exc_info:
        save(rid, req(), [], [], meta(selection=None))
    assert "SECRET-CONCERN" not in str(exc_info.value)
    assert "SECRET-CONCERN" not in repr(exc_info.value)


# ---- 엔진 설정 ----


def test_engine_hides_parameters():
    engine = core_db.make_engine("postgresql+asyncpg://user:pw@localhost/db")
    assert engine.sync_engine.hide_parameters is True


def test_get_engine_requires_database_url(monkeypatch):
    monkeypatch.setattr(settings, "web_database_url", None)
    monkeypatch.setattr(settings, "database_url", None)
    web_db.clear_cache()
    core_db.get_engine.cache_clear()
    try:
        with pytest.raises(RuntimeError):
            web_db.get_engine()
    finally:
        web_db.clear_cache()
        core_db.get_engine.cache_clear()


def test_unique_constraint_name_lists_every_column():
    """(request_id, isbn) 제약 이름이 request_id 하나만 유니크한 것처럼 읽히면 안 된다."""
    table = RecommendationItem.__table__
    assert isinstance(table, Table)
    names = {c.name for c in table.constraints if isinstance(c, UniqueConstraint)}
    assert names == {"uq_recommendation_item_request_id_isbn"}
