import json
from pathlib import Path

from app.main import app

CANONICAL_V1_PATHS = frozenset(
    {
        "/api/v1/auth/apple/callback",
        "/api/v1/auth/kakao",
        "/api/v1/me",
        "/api/v1/me/consents",
        "/api/v1/me/restore",
        "/api/v1/categories",
        "/api/v1/books",
        "/api/v1/books/rankings",
        "/api/v1/books/{isbn}",
        "/api/v1/books/{isbn}/libraries",
        "/api/v1/recommendations",
        "/api/v1/recommendations/{request_id}/feedback",
        "/api/v1/recommendations/{request_id}/clicks",
        "/api/v1/recommendations/{request_id}/profile",
        "/api/v1/reading-records",
        "/api/v1/reading-records/stats",
        "/api/v1/reading-records/calendar",
        "/api/v1/reading-records/insight",
        "/api/v1/reading-records/export",
        "/api/v1/reading-records/{record_id}",
        "/api/v1/manual-books",
        "/api/v1/manual-books/{book_id}",
        "/api/v1/reading-goals",
        "/api/v1/reading-goals/{year}",
        "/api/v1/librarian/messages",
        "/api/v1/kids/children",
        "/api/v1/kids/children/{child_id}",
        "/api/v1/kids/children/{child_id}/read-books",
        "/api/v1/kids/children/{child_id}/read-books/summary",
        "/api/v1/kids/children/{child_id}/reading-goals",
        "/api/v1/kids/reading-goals/{goal_id}",
        "/api/v1/kids/scraps",
        "/api/v1/kids/scraps/{isbn13}",
        "/api/v1/kids/books/{isbn13}/reviews",
        "/api/v1/kids/books",
        "/api/v1/kids/books/rankings",
        "/api/v1/kids/books/{isbn}",
        "/api/v1/kids/children/{child_id}/literacy/sessions",
        "/api/v1/kids/children/{child_id}/literacy/word-answers",
        "/api/v1/kids/children/{child_id}/literacy/assessments",
        "/api/v1/kids/librarian/messages",
        "/api/v1/kids/children/{child_id}/consult",
        "/api/v1/kids/children/{child_id}/reading-analysis",
        "/api/v1/kids/children/{child_id}/reading-plan",
        "/api/v1/kids/children/{child_id}/recommendations",
        "/api/v1/kids/posts",
        "/api/v1/kids/posts/{post_id}",
        "/api/v1/kids/posts/{post_id}/image",
        "/api/v1/kids/posts/{post_id}/like",
        "/api/v1/kids/posts/{post_id}/comments",
        "/api/v1/kids/comments/{comment_id}",
        "/api/v1/kids/reports",
        "/api/v1/kids/blocks",
        "/api/v1/kids/blocks/{block_id}",
        "/api/v1/kids/community/images",
        "/api/v1/kids/popups/current",
        "/api/v1/kids/admin/stats",
        "/api/v1/kids/admin/literacy-items",
        "/api/v1/kids/admin/users",
        "/api/v1/kids/admin/users/{user_id}",
        "/api/v1/kids/admin/reports",
        "/api/v1/kids/admin/reports/{report_id}",
        "/api/v1/kids/admin/posts",
        "/api/v1/kids/admin/posts/{post_id}",
        "/api/v1/kids/admin/posts/{post_id}/image",
        "/api/v1/kids/admin/comments",
        "/api/v1/kids/admin/comments/{comment_id}",
        "/api/v1/kids/admin/popups",
        "/api/v1/kids/admin/popups/{popup_id}",
    }
)


def test_openapi_json_is_up_to_date():
    """스키마를 바꾸면 openapi.json도 다시 만든다(README 참고). 프런트 타입의 원천이다."""
    committed = json.loads((Path(__file__).parents[1] / "openapi.json").read_text(encoding="utf-8"))
    assert committed == app.openapi()

    paths = committed["paths"]
    assert all(p.startswith("/api/v1/") for p in paths)
    assert len(paths) == len(CANONICAL_V1_PATHS) == 69
    assert set(paths) == CANONICAL_V1_PATHS
    assert sum(len(ops) for ops in paths.values()) == 95

    responses = paths["/api/v1/recommendations"]["post"]["responses"]
    assert "400" in responses
    assert "503" in responses
    assert "422" not in responses

    # 소장 조회는 장애도 200(status: unavailable)으로 돌려준다
    lib = paths["/api/v1/books/{isbn}/libraries"]["get"]["responses"]
    assert "400" in lib
    assert "429" in lib
    assert "422" not in lib
    assert "503" not in lib


def test_every_operation_is_described():
    """openapi.json이 유일한 API 명세라 모든 경로에 요약과 설명이 있어야 한다."""
    missing = [
        f"{method.upper()} {path}"
        for path, operations in app.openapi()["paths"].items()
        for method, operation in operations.items()
        if not operation.get("description") or operation["summary"].isascii()
    ]
    assert missing == []


def test_health_is_up_and_not_in_the_api_schema():
    from fastapi.testclient import TestClient

    assert TestClient(app).get("/health").json() == {"status": "ok"}
    assert "/health" not in app.openapi()["paths"]


# 이미 있는 충돌(#99의 독서 목표). 새 스키마는 다른 모듈과 클래스 이름이 겹치지 않게 짓는다
_KNOWN_NAME_COLLISIONS = {
    "app__modules__bookok__goals__schemas__GoalItem",
    "app__modules__bookok__goals__schemas__GoalListResponse",
    "app__modules__kids__reading_goals__schemas__GoalItem",
    "app__modules__kids__reading_goals__schemas__GoalListResponse",
}


def test_schema_names_do_not_collide() -> None:
    """클래스 이름이 겹치면 FastAPI가 양쪽 이름을 모듈 경로로 바꿔 기존 계약이 깨진다."""
    schemas = app.openapi()["components"]["schemas"]
    assert {name for name in schemas if "__" in name} <= _KNOWN_NAME_COLLISIONS
