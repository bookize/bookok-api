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


API_DESCRIPTION = """\
북콕 공용 백엔드. 웹, 키즈 앱, 성인 앱이 함께 쓴다. 이 문서가 API 계약의 기준이다.

## 공통 규칙

- JSON 필드는 camelCase다. 오류 코드 같은 값은 snake_case다.
- 정식 경로는 `/api/v1/*`다. 옛 `/api/*` 별칭은 이 문서에 없고 응답에 `Deprecation: true`
  헤더가 붙는다.
- 로그인이 필요한 경로는 `Authorization: Bearer <Firebase ID 토큰>`을 받는다
  (전환기에는 키즈 앱의 Supabase 토큰도). 회원은 첫 요청 때 만들어진다.
- `/api/v1/kids/*`는 App Check 헤더 `X-Firebase-AppCheck`도 받는다. 서버가 강제(enforce)로
  설정됐을 때만 없거나 잘못된 토큰을 거절한다.
- 목록의 `nextCursor`가 null이면 마지막 페이지다.

## 오류

본문은 `{"error": "<코드>"}`다. 경로마다 다른 코드는 그 경로의 응답 설명에 있다.

| HTTP | `error` | 뜻 |
| --- | --- | --- |
| 400 | `invalid_input` | 입력 검증 실패. `field`에 문제 필드 이름(모르면 null) |
| 401 | `unauthorized` | 로그인 토큰이 없거나 잘못됨(`WWW-Authenticate: Bearer`) |
| 401 | `app_check_required` | App Check 토큰이 없거나 잘못됨(강제일 때만) |
| 403 | `app_not_allowed` | 이 경로를 부를 수 없는 앱(강제일 때만) |
| 403 | `account_deleted` | 탈퇴 유예 중. `POST /api/v1/me/restore`만 부를 수 있다 |
| 404 | `not_found` | 없거나 내 것이 아님. 둘을 구분해 알리지 않는다 |
| 429 | `rate_limited` | 요청 제한 초과 |
| 503 | `upstream_unavailable` | 외부 API·DB 장애, 또는 아직 켜지 않은 기능 |

일부 장애는 오류 대신 200으로 돌려주고 필드로 알린다(추천의 `concernApplied`, 소장 도서관의
`status: "unavailable"`).

## 요청 제한

429 본문에 `reason`이 있으면 그 값으로 안내 문구를 고른다. 다시 부를 수 있는 때를 아는 제한은
`Retry-After` 헤더(초)도 준다. 하루 한도는 한국 시간 자정에 초기화한다.

| `reason` | 뜻 | 안내 예 |
| --- | --- | --- |
| `minute` | 짧은 시간(1분~1시간) 한도 초과 | 잠시 후 다시 시도해 주세요 |
| `daily` | 하루 한도 초과 | 오늘 추천을 모두 사용했어요. 내일 다시 이용해 주세요 |
| `global` | 추천 서비스 전체 하루 한도 초과 | 오늘은 추천이 마감됐어요. 내일 다시 이용해 주세요 |

비로그인 추천은 IP와 익명 세션으로 제한한다. 웹은 브라우저마다 무작위 ID(`[A-Za-z0-9_-]` 8~64자)를
만들어 `X-Session-Id` 헤더로 보낸다. 제한에만 쓰고 저장하지 않으며, 없으면 IP로만 제한한다.
"""


def _install_openapi(application: FastAPI) -> None:
    def custom_openapi() -> dict[str, Any]:
        if application.openapi_schema:
            return application.openapi_schema
        schema = get_openapi(
            title=application.title,
            version=application.version,
            description=application.description,
            routes=application.routes,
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
    application = FastAPI(
        title=title, description=API_DESCRIPTION, lifespan=_lifespan(startup_checks)
    )
    register_error_handlers(application)
    if settings.cors_origins:  # 브라우저가 직접 호출하는 웹 출처(bookok.kr 등)만 허용한다
        add_cors(application, settings.cors_origins)
    for router in routers:
        application.include_router(router)
    application.add_api_route("/health", health, methods=["GET"], include_in_schema=False)
    _install_openapi(application)
    return application
