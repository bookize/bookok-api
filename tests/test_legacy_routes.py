"""구버전(/api/*) 호환성, /api/v1/* 등록·우선순위, 공유 한도, Deprecation 헤더 검증."""

import asyncio
import json
from contextlib import asynccontextmanager
from uuid import UUID, uuid4

import pytest
from fastapi.routing import APIRoute, iter_route_contexts
from fastapi.testclient import TestClient
from sqlalchemy import insert, text
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlalchemy.pool import StaticPool

from app.core import db as core_db
from app.core.config import settings
from app.core.ratelimit import RateLimiter
from app.integrations.yes24 import catalog
from app.integrations.yes24.catalog import SearchPage, Yes24Book
from app.main import app
from app.modules.common.books import router as books_router
from app.modules.kids import supabase as kids_supabase
from app.modules.kids.children import repository as kids_repository
from app.modules.web import db as web_db
from app.modules.web.db import WebBase
from app.modules.web.engagement import router as engagement_router
from app.modules.web.recommendations import router as recs_router
from app.modules.web.recommendations import service as recs_service
from app.modules.web.recommendations.quota import RecommendQuota
from app.modules.web.recommendations.schemas import RecommendResponse
from tests.auth_tokens import (
    ADULT_APP_ID,
    KIDS_APP_ID,
    app_check_token,
    firebase_token,
    supabase_token,
)

client = TestClient(app)

LEGACY_ROUTES: frozenset[tuple[str, str]] = frozenset(
    {
        ("POST", "/api/recommendations"),
        ("POST", "/api/feedback"),
        ("POST", "/api/clicks"),
        ("POST", "/api/recommendations/{request_id}/profile"),
        ("GET", "/api/books/{isbn}/libraries"),
        ("GET", "/api/me"),
        ("PATCH", "/api/me"),
        ("GET", "/api/me/consents"),
        ("POST", "/api/me/consents"),
        ("DELETE", "/api/me"),
        ("POST", "/api/me/restore"),
        ("GET", "/api/categories"),
        ("GET", "/api/books/search"),
        ("GET", "/api/books/home"),
        ("GET", "/api/books/{isbn}"),
        ("GET", "/api/kids/children"),
        ("PATCH", "/api/kids/children/{child_id}"),
        ("GET", "/api/stats"),
        ("GET", "/api/reading-records"),
        ("POST", "/api/reading-records"),
        ("GET", "/api/reading-records/{record_id}"),
        ("PATCH", "/api/reading-records/{record_id}"),
        ("DELETE", "/api/reading-records/{record_id}"),
        ("POST", "/api/manual-books"),
        ("GET", "/api/manual-books"),
        ("PATCH", "/api/manual-books/{book_id}"),
        ("DELETE", "/api/manual-books/{book_id}"),
        ("GET", "/api/reading-goals"),
        ("PUT", "/api/reading-goals/{year}"),
        ("DELETE", "/api/reading-goals/{year}"),
    }
)

V1_ROUTES: frozenset[tuple[str, str]] = frozenset(
    {
        ("POST", "/api/v1/auth/apple/callback"),
        ("POST", "/api/v1/auth/kakao"),
        ("POST", "/api/v1/recommendations"),
        ("POST", "/api/v1/recommendations/{request_id}/feedback"),
        ("POST", "/api/v1/recommendations/{request_id}/clicks"),
        ("POST", "/api/v1/recommendations/{request_id}/profile"),
        ("GET", "/api/v1/books/{isbn}/libraries"),
        ("GET", "/api/v1/me"),
        ("PATCH", "/api/v1/me"),
        ("GET", "/api/v1/me/consents"),
        ("POST", "/api/v1/me/consents"),
        ("DELETE", "/api/v1/me"),
        ("POST", "/api/v1/me/restore"),
        ("GET", "/api/v1/categories"),
        ("GET", "/api/v1/books"),
        ("GET", "/api/v1/books/rankings"),
        ("GET", "/api/v1/books/{isbn}"),
        ("GET", "/api/v1/kids/children"),
        ("PATCH", "/api/v1/kids/children/{child_id}"),
        # 키즈 Cloud SQL API(#50). 새 경로라 구버전 별칭이 없다
        ("POST", "/api/v1/kids/children"),
        ("DELETE", "/api/v1/kids/children/{child_id}"),
        ("GET", "/api/v1/kids/children/{child_id}/read-books"),
        ("POST", "/api/v1/kids/children/{child_id}/read-books"),
        ("GET", "/api/v1/kids/children/{child_id}/read-books/summary"),
        ("GET", "/api/v1/kids/children/{child_id}/reading-goals"),
        ("POST", "/api/v1/kids/children/{child_id}/reading-goals"),
        ("PATCH", "/api/v1/kids/reading-goals/{goal_id}"),
        ("DELETE", "/api/v1/kids/reading-goals/{goal_id}"),
        ("GET", "/api/v1/kids/scraps"),
        ("PUT", "/api/v1/kids/scraps/{isbn13}"),
        ("DELETE", "/api/v1/kids/scraps/{isbn13}"),
        ("GET", "/api/v1/kids/books/{isbn13}/reviews"),
        ("POST", "/api/v1/kids/books/{isbn13}/reviews"),
        ("GET", "/api/v1/kids/books"),
        ("GET", "/api/v1/kids/books/rankings"),
        ("GET", "/api/v1/kids/books/{isbn}"),
        ("POST", "/api/v1/kids/children/{child_id}/literacy/sessions"),
        ("POST", "/api/v1/kids/children/{child_id}/literacy/word-answers"),
        ("POST", "/api/v1/kids/children/{child_id}/literacy/assessments"),
        ("GET", "/api/v1/kids/children/{child_id}/literacy/assessments"),
        ("POST", "/api/v1/kids/librarian/messages"),
        ("POST", "/api/v1/kids/children/{child_id}/consult"),
        ("POST", "/api/v1/kids/children/{child_id}/reading-analysis"),
        ("POST", "/api/v1/kids/children/{child_id}/reading-plan"),
        ("GET", "/api/v1/kids/children/{child_id}/recommendations"),
        ("GET", "/api/v1/kids/posts"),
        ("POST", "/api/v1/kids/posts"),
        ("GET", "/api/v1/kids/posts/{post_id}"),
        ("DELETE", "/api/v1/kids/posts/{post_id}"),
        ("GET", "/api/v1/kids/posts/{post_id}/image"),
        ("PUT", "/api/v1/kids/posts/{post_id}/like"),
        ("DELETE", "/api/v1/kids/posts/{post_id}/like"),
        ("GET", "/api/v1/kids/posts/{post_id}/comments"),
        ("POST", "/api/v1/kids/posts/{post_id}/comments"),
        ("DELETE", "/api/v1/kids/comments/{comment_id}"),
        ("POST", "/api/v1/kids/reports"),
        ("GET", "/api/v1/kids/reports"),
        ("POST", "/api/v1/kids/blocks"),
        ("GET", "/api/v1/kids/blocks"),
        ("DELETE", "/api/v1/kids/blocks/{block_id}"),
        ("POST", "/api/v1/kids/community/images"),
        ("GET", "/api/v1/kids/popups/current"),
        # 관리자 API(#50, bookok-web /admin)
        ("GET", "/api/v1/kids/admin/stats"),
        ("GET", "/api/v1/kids/admin/literacy-items"),
        ("GET", "/api/v1/kids/admin/users"),
        ("PATCH", "/api/v1/kids/admin/users/{user_id}"),
        ("GET", "/api/v1/kids/admin/reports"),
        ("PATCH", "/api/v1/kids/admin/reports/{report_id}"),
        ("GET", "/api/v1/kids/admin/posts"),
        ("POST", "/api/v1/kids/admin/posts"),
        ("GET", "/api/v1/kids/admin/posts/{post_id}"),
        ("PATCH", "/api/v1/kids/admin/posts/{post_id}"),
        ("GET", "/api/v1/kids/admin/posts/{post_id}/image"),
        ("GET", "/api/v1/kids/admin/comments"),
        ("PATCH", "/api/v1/kids/admin/comments/{comment_id}"),
        ("GET", "/api/v1/kids/admin/popups"),
        ("POST", "/api/v1/kids/admin/popups"),
        ("PATCH", "/api/v1/kids/admin/popups/{popup_id}"),
        ("GET", "/api/v1/reading-records/stats"),
        ("GET", "/api/v1/reading-records"),
        ("POST", "/api/v1/reading-records"),
        ("GET", "/api/v1/reading-records/{record_id}"),
        ("PATCH", "/api/v1/reading-records/{record_id}"),
        ("DELETE", "/api/v1/reading-records/{record_id}"),
        ("POST", "/api/v1/manual-books"),
        ("GET", "/api/v1/manual-books"),
        ("PATCH", "/api/v1/manual-books/{book_id}"),
        ("DELETE", "/api/v1/manual-books/{book_id}"),
        ("GET", "/api/v1/reading-goals"),
        ("PUT", "/api/v1/reading-goals/{year}"),
        ("DELETE", "/api/v1/reading-goals/{year}"),
        ("POST", "/api/v1/librarian/messages"),
        # 독서 분석·CSV(#127). 새 경로라 구버전 별칭이 없다
        ("GET", "/api/v1/reading-records/calendar"),
        ("POST", "/api/v1/reading-records/insight"),
        ("GET", "/api/v1/reading-records/export"),
    }
)


def _member_headers(prefix: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {firebase_token(f'{prefix}_{uuid4().hex[:8]}')}"}


def _sample_yes24_book(isbn13: str = "9791141691370") -> Yes24Book:
    return Yes24Book(
        isbn13=isbn13,
        title="테스트 도서",
        author="홍길동 지음",
        publisher="테스트출판",
        cover="https://example.com/cover.jpg",
        link="https://www.yes24.com/goods/1",
        publish_date="20260101",
        source_category="국내도서>소설/시/희곡>한국소설",
        star_score=9.0,
        pages=200,
    )


def test_all_30_legacy_routes_are_hidden_and_v1_routes_are_in_openapi() -> None:
    assert len(LEGACY_ROUTES) == 30
    assert len(V1_ROUTES) == 95

    found_legacy: set[tuple[str, str]] = set()
    found_v1: set[tuple[str, str]] = set()

    for ctx in iter_route_contexts(app.routes):
        route = ctx.route
        path = ctx.path or ""
        if not isinstance(route, APIRoute) or not path.startswith("/api/"):
            continue
        for method in route.methods or ():
            pair = (method, path)
            if path.startswith("/api/v1/"):
                assert ctx.include_in_schema is True, f"{pair} should be in OpenAPI schema"
                found_v1.add(pair)
            else:
                assert ctx.include_in_schema is False, f"{pair} must have include_in_schema=False"
                assert route.include_in_schema is False
                found_legacy.add(pair)

    assert found_legacy == LEGACY_ROUTES
    assert found_v1 == V1_ROUTES

    openapi_paths = app.openapi()["paths"]
    for _, path in LEGACY_ROUTES:
        assert path not in openapi_paths
    for method, path in V1_ROUTES:
        assert path in openapi_paths
        assert method.lower() in openapi_paths[path]


def test_v1_static_routes_are_not_shadowed_by_parameter_routes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # /api/v1/reading-records/stats가 /{record_id}로 해석되면 400(record_id)이 난다.
    stats_resp = client.get("/api/v1/reading-records/stats")
    assert stats_resp.status_code == 401
    assert stats_resp.json() == {"error": "unauthorized"}

    # /api/v1/books/rankings가 /{isbn}으로 해석되면 400(isbn)이 난다.
    monkeypatch.setattr(
        books_router, "_limiter", RateLimiter(books_router.RATE_LIMIT_PER_MINUTE, 60.0)
    )

    async def fake_ranking(kind: str, category_id: str, page_size: int) -> list[Yes24Book]:
        return [_sample_yes24_book()]

    monkeypatch.setattr(catalog, "list_ranking", fake_ranking)
    rankings_resp = client.get("/api/v1/books/rankings")
    assert rankings_resp.status_code == 200
    assert len(rankings_resp.json()["items"]) == 1


def test_books_search_exhausted_via_legacy_blocks_v1(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        books_router, "_limiter", RateLimiter(books_router.RATE_LIMIT_PER_MINUTE, 60.0)
    )

    async def fake_search(q: str, page: int) -> SearchPage:
        return SearchPage(total_count=1, page=page, page_size=10, items=[_sample_yes24_book()])

    monkeypatch.setattr(catalog, "search", fake_search)

    for _ in range(books_router.RATE_LIMIT_PER_MINUTE):
        resp = client.get("/api/books/search", params={"q": "소설"})
        assert resp.status_code == 200
        assert resp.headers["deprecation"] == "true"

    blocked = client.get("/api/v1/books", params={"q": "소설"})
    assert blocked.status_code == 429
    assert blocked.json() == {"error": "rate_limited"}


def test_recommendations_quota_exhausted_via_legacy_blocks_v1(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(recs_router, "_quota", RecommendQuota())

    async def fake_recommend(req: object) -> RecommendResponse:
        return RecommendResponse(
            request_id=UUID("6f1c2e7a-1b2c-4d3e-8f90-123456789abc"),
            concern_applied=True,
            items=[],
        )

    monkeypatch.setattr(recs_service, "recommend", fake_recommend)
    payload = {"concern": "이직 고민"}

    for _ in range(3):
        resp = client.post("/api/recommendations", json=payload)
        assert resp.status_code == 200
        assert resp.headers["deprecation"] == "true"

    blocked = client.post("/api/v1/recommendations", json=payload)
    assert blocked.status_code == 429
    assert blocked.json() == {"error": "rate_limited", "reason": "minute"}


def test_reading_records_create_quota_exhausted_via_legacy_blocks_v1(
    auth_settings: None, memory_db: object
) -> None:
    headers = _member_headers("legacyRecLimit")
    book_resp = client.post("/api/v1/manual-books", json={"title": "테스트 책"}, headers=headers)
    assert book_resp.status_code == 201
    book_id = book_resp.json()["id"]

    for day in range(1, 31):
        resp = client.post(
            "/api/reading-records",
            json={"bookId": book_id, "readDate": f"2025-01-{day:02d}", "rating": 4},
            headers=headers,
        )
        assert resp.status_code == 201
        assert resp.headers["deprecation"] == "true"

    blocked = client.post(
        "/api/v1/reading-records",
        json={"bookId": book_id, "readDate": "2025-02-01", "rating": 4},
        headers=headers,
    )
    assert blocked.status_code == 429
    assert blocked.json()["error"] == "rate_limited"


def test_manual_books_create_quota_exhausted_via_legacy_blocks_v1(
    auth_settings: None, memory_db: object
) -> None:
    headers = _member_headers("legacyBookLimit")

    for idx in range(30):
        resp = client.post(
            "/api/manual-books",
            json={"title": f"직접 입력 도서 {idx}"},
            headers=headers,
        )
        assert resp.status_code == 201
        assert resp.headers["deprecation"] == "true"

    blocked = client.post(
        "/api/v1/manual-books",
        json={"title": "한도 초과 도서"},
        headers=headers,
    )
    assert blocked.status_code == 429
    assert blocked.json()["error"] == "rate_limited"


def test_legacy_clicks_text_plain_beacon_returns_204_and_404_with_deprecation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = core_db.make_engine(
        "sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    maker = async_sessionmaker(engine, expire_on_commit=False)
    request_id = uuid4()
    isbn = "9791100000001"

    async def setup() -> None:
        async with engine.begin() as conn:
            await conn.run_sync(WebBase.metadata.create_all)
            await conn.execute(
                text(
                    "insert into recommendation_request"
                    " (request_id, age_group, kdc, page_range, result_count, latency_ms, degraded)"
                    " values (:id, '30', '[]', 'any', 1, 1, '[]')"
                ),
                {"id": request_id.hex},
            )
            await conn.execute(
                text(
                    "insert into recommendation_item (request_id, rank, isbn, reason_type)"
                    " values (:id, 1, :isbn, 'template')"
                ),
                {"id": request_id.hex, "isbn": isbn},
            )

    asyncio.run(setup())

    @asynccontextmanager
    async def _tx():
        async with maker() as session, session.begin():
            yield session

    monkeypatch.setattr(web_db, "get_sessionmaker", lambda: maker)
    monkeypatch.setattr(web_db, "transaction", _tx)
    monkeypatch.setattr(engagement_router, "_limiter", RateLimiter(100, 60.0))

    try:
        ok = client.post(
            "/api/clicks",
            content=json.dumps({"requestId": str(request_id), "isbn": isbn, "target": "buy"}),
            headers={"Content-Type": "text/plain"},
        )
        assert ok.status_code == 204
        assert ok.headers["deprecation"] == "true"

        missing = client.post(
            "/api/clicks",
            content=json.dumps({"requestId": str(uuid4()), "isbn": isbn, "target": "buy"}),
            headers={"Content-Type": "text/plain"},
        )
        assert missing.status_code == 404
        assert missing.json() == {"error": "not_found"}
        assert missing.headers["deprecation"] == "true"
    finally:
        asyncio.run(engine.dispose())


def test_legacy_deletes_return_deprecation_header_on_204_and_404(
    auth_settings: None, memory_db: object
) -> None:
    headers = _member_headers("legacyDelete")

    book_resp = client.post(
        "/api/v1/manual-books", json={"title": "삭제 테스트 책"}, headers=headers
    )
    assert book_resp.status_code == 201
    book_id = book_resp.json()["id"]

    rec_resp = client.post(
        "/api/v1/reading-records",
        json={"bookId": book_id, "readDate": "2025-03-01", "rating": 4},
        headers=headers,
    )
    assert rec_resp.status_code == 201
    record_id = rec_resp.json()["id"]

    del_rec_ok = client.delete(f"/api/reading-records/{record_id}", headers=headers)
    assert del_rec_ok.status_code == 204
    assert del_rec_ok.headers["deprecation"] == "true"

    del_rec_missing = client.delete(f"/api/reading-records/{record_id}", headers=headers)
    assert del_rec_missing.status_code == 404
    assert del_rec_missing.headers["deprecation"] == "true"

    del_book_ok = client.delete(f"/api/manual-books/{book_id}", headers=headers)
    assert del_book_ok.status_code == 204
    assert del_book_ok.headers["deprecation"] == "true"

    del_book_missing = client.delete(f"/api/manual-books/{book_id}", headers=headers)
    assert del_book_missing.status_code == 404
    assert del_book_missing.headers["deprecation"] == "true"

    put_goal = client.put("/api/reading-goals/2026", json={"targetCount": 12}, headers=headers)
    assert put_goal.status_code == 200

    del_goal_ok = client.delete("/api/reading-goals/2026", headers=headers)
    assert del_goal_ok.status_code == 204
    assert del_goal_ok.headers["deprecation"] == "true"

    del_goal_missing = client.delete("/api/reading-goals/2026", headers=headers)
    assert del_goal_missing.status_code == 404
    assert del_goal_missing.headers["deprecation"] == "true"


def test_legacy_kids_children_enforces_app_check_identically_to_v1(
    auth_settings: None, memory_db: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = core_db.make_engine(
        "sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    maker = async_sessionmaker(engine, expire_on_commit=False)
    parent_id = uuid4()

    async def setup() -> None:
        async with engine.begin() as conn:
            await conn.run_sync(kids_repository._supabase.create_all)
            await conn.execute(
                insert(kids_repository.children),
                [{"id": 1, "parent_id": parent_id, "name": "가", "nickname": "별명"}],
            )

    asyncio.run(setup())
    monkeypatch.setattr(kids_supabase, "get_kids_sessionmaker", lambda: maker)
    monkeypatch.setattr(settings, "kids_supabase_enabled", True)
    monkeypatch.setattr(settings, "app_check_mode_kids", "enforce")

    base_headers = {"Authorization": f"Bearer {supabase_token(str(parent_id))}"}
    try:
        for path in ("/api/kids/children", "/api/v1/kids/children"):
            missing = client.get(path, headers=base_headers)
            assert missing.status_code == 401
            assert missing.json() == {"error": "app_check_required"}

            adult = client.get(
                path,
                headers={**base_headers, "X-Firebase-AppCheck": app_check_token(ADULT_APP_ID)},
            )
            assert adult.status_code == 403
            assert adult.json() == {"error": "app_not_allowed"}

            allowed = client.get(
                path,
                headers={**base_headers, "X-Firebase-AppCheck": app_check_token(KIDS_APP_ID)},
            )
            assert allowed.status_code == 200
            assert [c["id"] for c in allowed.json()] == [1]
            if path.startswith("/api/kids/"):
                assert allowed.headers["deprecation"] == "true"
    finally:
        asyncio.run(engine.dispose())
