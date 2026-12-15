"""앱 공통 설정(오류 처리, CORS, 헬스 체크, OpenAPI 정리). 모듈 라우터는 진입점이 고른다."""

from collections.abc import AsyncGenerator, Callable, Sequence
from contextlib import asynccontextmanager
from typing import Any

from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.utils import get_openapi

from app.core.config import settings
from app.core.errors import register_error_handlers
from app.core.logging import install_log_filters
from app.integrations.llm import aclose_clients

install_log_filters()  # uvicorn access log에 클라이언트 IP와 동네(region 쿼리)를 남기지 않는다


StartupCheck = Callable[[], object]


def _lifespan(startup_checks: Sequence[StartupCheck]):
    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncGenerator[None]:
        for check in startup_checks:  # 필수 설정이 없으면 요청을 받기 전에 실패한다
            check()
        yield
        await aclose_clients()  # 루프별로 캐시한 LLM 클라이언트의 연결을 닫는다

    return lifespan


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


async def health() -> dict[str, str]:
    """업타임 체크용. run.app 주소는 /healthz를 Cloud Run 앞단이 가로채므로 /health를 쓴다."""
    return {"status": "ok"}


def _install_openapi(application: FastAPI) -> None:
    def custom_openapi() -> dict[str, Any]:
        if application.openapi_schema:
            return application.openapi_schema
        schema = get_openapi(
            title=application.title, version=application.version, routes=application.routes
        )
        for path_item in schema.get("paths", {}).values():
            for operation in path_item.values():
                if isinstance(operation, dict):
                    operation.get("responses", {}).pop("422", None)
        schemas = schema.get("components", {}).get("schemas", {})
        schemas.pop("HTTPValidationError", None)
        schemas.pop("ValidationError", None)
        application.openapi_schema = schema
        return schema

    application.openapi = custom_openapi  # type: ignore[method-assign]


def create_app(
    routers: Sequence[APIRouter],
    *,
    title: str = "bookok-api",
    startup_checks: Sequence[StartupCheck] = (),
) -> FastAPI:
    """공통 설정(오류 처리, CORS, 헬스 체크, OpenAPI 정리)을 갖춘 앱에 `routers`만 붙인다.

    전체 앱(`app.main:app`, Cloud Run)과 웹 전용 앱(`app.web_main:app`, Vercel)이 같은 설정을 쓴다.
    `startup_checks`는 앱이 시작할 때(lifespan) 차례로 불러 필수 설정을 확인한다.
    """
    application = FastAPI(title=title, lifespan=_lifespan(startup_checks))
    register_error_handlers(application)
    if settings.cors_origins:  # 브라우저가 직접 호출하는 웹 출처(bookok.kr 등)만 허용한다
        add_cors(application, settings.cors_origins)
    for router in routers:
        application.include_router(router)
    application.add_api_route("/health", health, methods=["GET"], include_in_schema=False)
    _install_openapi(application)
    return application
