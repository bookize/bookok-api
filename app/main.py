from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.utils import get_openapi

from app.core.config import settings
from app.core.errors import register_error_handlers
from app.core.logging import install_log_filters
from app.features.account.router import router as account_router
from app.features.books.router import router as books_router
from app.features.categories.router import router as categories_router
from app.features.engagement.router import router as engagement_router
from app.features.goals.router import router as goals_router
from app.features.kids.router import router as kids_router
from app.features.librarian.router import router as librarian_router
from app.features.libraries.router import router as libraries_router
from app.features.recommendations.router import router as recommendations_router
from app.features.records.router import router as records_router
from app.features.stats.router import router as stats_router
from app.integrations.llm import aclose_clients

install_log_filters()  # uvicorn access log에 클라이언트 IP와 동네(region 쿼리)를 남기지 않는다


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncGenerator[None]:
    yield
    await aclose_clients()  # 루프별로 캐시한 LLM 클라이언트의 연결을 닫는다


app = FastAPI(title="bookok-api", lifespan=lifespan)
register_error_handlers(app)

# 브라우저는 교차 출처 요청 전에 preflight로 메서드를 확인한다. API가 쓰는 메서드를 모두 허용해야
# 웹 앱이 호출할 수 있다(tests/test_cors.py가 확인한다). DELETE는 기록 삭제·탈퇴가, PUT은 연간 독서
# 목표 정하기가 쓴다.
CORS_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE"]
CORS_HEADERS = ["Content-Type", "X-Session-Id", "Authorization", "X-Firebase-AppCheck"]


def add_cors(application: FastAPI, origins: list[str]) -> None:
    application.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_methods=CORS_METHODS,
        allow_headers=CORS_HEADERS,
        expose_headers=["Retry-After"],
        max_age=600,
    )


if settings.cors_origins:  # 브라우저가 직접 호출하는 웹 출처(bookok.kr 등)만 허용한다
    add_cors(app, settings.cors_origins)
app.include_router(recommendations_router)
app.include_router(engagement_router)
app.include_router(libraries_router)
app.include_router(account_router)
app.include_router(kids_router)
app.include_router(categories_router)
app.include_router(books_router)
app.include_router(records_router)
app.include_router(stats_router)
app.include_router(goals_router)
app.include_router(librarian_router)


# 업타임 체크용. run.app 주소는 /healthz를 Cloud Run 앞단이 가로채므로 /health를 쓴다.
@app.get("/health", include_in_schema=False)
async def health() -> dict[str, str]:
    return {"status": "ok"}


def custom_openapi() -> dict[str, Any]:
    if app.openapi_schema:
        return app.openapi_schema
    schema = get_openapi(title=app.title, version=app.version, routes=app.routes)
    for path_item in schema.get("paths", {}).values():
        for operation in path_item.values():
            if isinstance(operation, dict):
                operation.get("responses", {}).pop("422", None)
    schemas = schema.get("components", {}).get("schemas", {})
    schemas.pop("HTTPValidationError", None)
    schemas.pop("ValidationError", None)
    app.openapi_schema = schema
    return schema


app.openapi = custom_openapi
