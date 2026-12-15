from typing import Annotated

from fastapi import APIRouter, Body, Header, Request
from fastapi.openapi.models import Example

from app.core.client_ip import client_ip
from app.core.deprecation import DeprecatedRoute
from app.core.errors import ErrorResponse, InvalidInputError, RateLimitedError

from . import service
from .quota import RecommendQuota
from .schemas import RecommendRequest, RecommendResponse

v1_router = APIRouter(prefix="/api/v1")
legacy_router = APIRouter(prefix="/api", route_class=DeprecatedRoute, include_in_schema=False)
_quota = RecommendQuota()

_DESCRIPTION = """\
고민 하나를 받아 고민에 맞는 책 3권과 추천 이유를 돌려준다. 연령·분야·분량은 받지 않는다
(예전 요청의 `ageGroup`·`kdc`·`pageRange`는 보내도 무시한다).

**처리 흐름**
1. 검색어: LLM이 고민에서 책 검색어 1~3개를 뽑는다
2. 후보: 검색어마다 예스24 도서 검색(소개·목차·쪽수 포함)으로 받아 번갈아 담고,
   같은 책과 수험서·자격증·참고서·문제집·잡지를 빼 최대 30권
3. 순위: LLM이 고민과 후보의 제목·소개·목차를 보고 적합도로 3권을 고른다
4. 추천 이유: LLM이 책마다 이유를 만들고, 입력에 없는 고유명사·숫자가 있으면 정해진 문장으로 바꾼다

**장애 시 동작** (가능하면 200으로 돌려주고 필드로 알린다)
- 검색어 LLM 장애: 고민의 낱말로 검색한다
- 재순위 LLM 장애: 검색 결과 순 3권, `concernApplied: false`, 추천 이유는 `reasonType: "template"`
- 추천 이유 LLM 장애·생성 결과 검사 실패·적합도가 기준 미만인 책:
  고른 책은 그대로, 해당 책의 `reasonType: "template"`
- 예스24 일부 검색만 실패: 남은 검색 결과로 추천
- 예스24 검색 전체 실패: 503

**호출 제한** (비로그인)
- IP·세션(`X-Session-Id`)마다 하루 10회, 1분에 3회. 둘 다 한도 안이어야 받는다
- 서비스 전체 하루 1,000회
- 하루는 한국 시간 자정에 초기화. 입력 검증을 통과한 요청만 센다
- 넘으면 429와 `reason`(`minute`·`daily`·`global`), `Retry-After` 헤더(초)

검색 결과가 3권보다 적으면 있는 만큼(0~2권) 돌려준다.
소장 도서관은 이 응답에 없다. 사용자가 책을 펼칠 때
`GET /api/v1/books/{isbn}/libraries`로 따로 조회한다.
결과를 보여 주기 전 받는 성별·연령대는
`POST /api/v1/recommendations/{requestId}/profile`로 따로 보낸다.
"""

_REQUEST_EXAMPLES: dict[str, Example] = {
    "basic": {
        "summary": "고민",
        "value": {"concern": "이직을 고민 중인데 용기가 나지 않아요"},
    },
    "light": {
        "summary": "가볍게 읽을 책",
        "value": {"concern": "요즘 집중력이 떨어져서 가볍게 읽을 책이 필요해요"},
    },
}

_ITEM = {
    "isbn": "9791162544327",
    "title": "…",
    "author": "…",
    "coverUrl": "https://image.yes24.com/goods/…",
    "pages": 248,
    "reason": "…",
    "reasonType": "llm",
    "buyUrl": "https://www.yes24.com/product/goods/…",
}
_RESPONSE_EXAMPLES = {
    "ok": {
        "summary": "정상(고민 반영)",
        "value": {
            "requestId": "6f1c2e7a-1b2c-4d3e-8f90-123456789abc",
            "concernApplied": True,
            "items": [_ITEM, _ITEM, _ITEM],
        },
    },
    "search_order": {
        "summary": "재순위 장애(검색 결과 순 3권, 고민 미반영)",
        "value": {
            "requestId": "6f1c2e7a-1b2c-4d3e-8f90-123456789abc",
            "concernApplied": False,
            "items": [{**_ITEM, "reasonType": "template"}] * 3,
        },
    },
    "few": {
        "summary": "검색 결과가 3권 미만",
        "value": {
            "requestId": "6f1c2e7a-1b2c-4d3e-8f90-123456789abc",
            "concernApplied": True,
            "items": [_ITEM],
        },
    },
}
_BAD_EXAMPLES = {
    "concern": {
        "summary": "고민이 비어 있거나 500자 초과",
        "value": {"error": "invalid_input", "field": "concern"},
    },
}


@v1_router.post(
    "/recommendations",
    response_model=RecommendResponse,
    tags=["추천"],
    summary="고민 맞춤 도서 추천",
    description=_DESCRIPTION,
    response_description="추천 책 0~3권과 이유. LLM 장애는 200으로 돌려주고 필드로 알린다",
    responses={
        200: {"content": {"application/json": {"examples": _RESPONSE_EXAMPLES}}},
        400: {
            "model": InvalidInputError,
            "description": "입력 검증 실패. `field`에 잘못된 요청 필드 이름(camelCase)",
            "content": {"application/json": {"examples": _BAD_EXAMPLES}},
        },
        429: {
            "model": RateLimitedError,
            "description": "호출 제한 초과. `reason`으로 안내 문구를 고른다",
            "content": {
                "application/json": {
                    "examples": {
                        "minute": {
                            "summary": "1분 한도",
                            "value": {"error": "rate_limited", "reason": "minute"},
                        },
                        "daily": {
                            "summary": "사용자 하루 한도",
                            "value": {"error": "rate_limited", "reason": "daily"},
                        },
                        "global": {
                            "summary": "서비스 전체 하루 한도",
                            "value": {"error": "rate_limited", "reason": "global"},
                        },
                    }
                }
            },
        },
        503: {
            "model": ErrorResponse,
            "description": "예스24 검색 전체 장애로 추천을 만들 수 없음",
            "content": {"application/json": {"example": {"error": "upstream_unavailable"}}},
        },
    },
)
@legacy_router.post("/recommendations", response_model=RecommendResponse)
async def create_recommendation(
    request: Request,
    req: Annotated[RecommendRequest, Body(openapi_examples=_REQUEST_EXAMPLES)],
    session_id: Annotated[
        str | None,
        Header(
            alias="X-Session-Id",
            pattern=r"^[A-Za-z0-9_-]{8,64}$",
            description="브라우저마다 만든 익명 ID. 호출 제한에만 쓰고 저장하지 않는다",
        ),
    ] = None,
) -> RecommendResponse:
    # 본문·헤더 검증을 통과한 뒤에 센다(잘못된 입력은 한도를 쓰지 않는다)
    _quota.acquire(client_ip(request), session_id)
    return await service.recommend(req)
