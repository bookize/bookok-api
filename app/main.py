from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.utils import get_openapi

from app.core.config import settings
from app.core.errors import register_error_handlers
from app.core.logging import install_log_filters
from app.integrations.llm import aclose_clients
from app.modules.bookok.router import legacy_router as bookok_legacy_router
from app.modules.bookok.router import v1_router as bookok_v1_router
from app.modules.common.router import legacy_router as common_legacy_router
from app.modules.common.router import v1_router as common_v1_router
from app.modules.kids.router import legacy_router as kids_legacy_router
from app.modules.kids.router import v1_router as kids_v1_router
from app.modules.web.router import legacy_router as web_legacy_router
from app.modules.web.router import v1_router as web_v1_router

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
app.include_router(web_v1_router)
app.include_router(web_legacy_router)
app.include_router(common_v1_router)
app.include_router(common_legacy_router)
app.include_router(kids_v1_router)
app.include_router(kids_legacy_router)
app.include_router(bookok_v1_router)
app.include_router(bookok_legacy_router)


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
