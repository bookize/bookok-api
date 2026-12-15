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
연령·분야·분량·고민을 받아 정보나루 인기 대출 도서 중 고민에 맞는 책 3권과 추천 이유를 돌려준다.

**처리 흐름**
1. 후보: 분야마다 연령별 최근 1년 인기 대출(정보나루)을 받아 학습참고서(초등이 아니면 아동 도서도)와
   같은 책의 다른 권을 빼고 30권. 거른 뒤 후보가 적은 분야만 고르면 30권보다 적을 수 있다
2. 책 정보: 후보마다 예스24에서 제목·표지·소개·목차·쪽수를 받는다
3. 분량 필터: `pageRange` 밖의 책을 뺀다
4. 순위: 고민과 책 소개의 임베딩 유사도 상위 3권
5. 추천 이유: LLM이 책마다 이유를 만들고, 입력에 없는 고유명사·숫자가 있으면 정해진 문장으로 바꾼다

**장애 시 동작** (가능하면 200으로 돌려주고 필드로 알린다)
- 임베딩 장애: 대출 많은 순 3권, `concernApplied: false`, 추천 이유는 `reasonType: "template"`
- LLM 장애·생성 결과 검사 실패·고민과의 유사도가 기준 미만인 책:
  고른 책은 그대로, 해당 책의 `reasonType: "template"`
- 예스24에서 정보를 못 받은 책: 빼고 추천
- 정보나루 일부 분야만 실패: 남은 분야로 추천
- 정보나루 전체 실패 또는 예스24 전체 실패: 503

**호출 제한** (비로그인)
- IP·세션(`X-Session-Id`)마다 하루 10회, 1분에 3회. 둘 다 한도 안이어야 받는다
- 서비스 전체 하루 1,000회
- 하루는 한국 시간 자정에 초기화. 입력 검증을 통과한 요청만 센다
- 넘으면 429와 `reason`(`minute`·`daily`·`global`), `Retry-After` 헤더(초)

조건에 맞는 책이 3권보다 적으면 있는 만큼(0~2권) 돌려준다.
소장 도서관은 이 응답에 없다. 사용자가 책을 펼칠 때
`GET /api/v1/books/{isbn}/libraries`로 따로 조회한다.
"""

_REQUEST_EXAMPLES: dict[str, Example] = {
    "basic": {
        "summary": "분야 2개",
        "value": {
            "ageGroup": "30",
            "kdc": ["1", "8"],
            "pageRange": "201-350",
            "concern": "이직을 고민 중인데 용기가 나지 않아요",
        },
    },
    "any_length": {
        "summary": "분야 1개, 분량 상관없음",
        "value": {
            "ageGroup": "50",
            "kdc": ["9"],
            "pageRange": "any",
            "concern": "은퇴 후에 무엇을 하며 살지 막막해요",
        },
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
            "relaxSuggestions": [],
        },
    },
    "loan_order": {
        "summary": "임베딩 장애(대출순 3권, 고민 미반영)",
        "value": {
            "requestId": "6f1c2e7a-1b2c-4d3e-8f90-123456789abc",
            "concernApplied": False,
            "items": [{**_ITEM, "reasonType": "template"}] * 3,
            "relaxSuggestions": [],
        },
    },
    "few": {
        "summary": "조건에 맞는 책이 3권 미만(조건 완화 제안은 구현 예정)",
        "value": {
            "requestId": "6f1c2e7a-1b2c-4d3e-8f90-123456789abc",
            "concernApplied": True,
            "items": [_ITEM],
            "relaxSuggestions": [],
        },
    },
}
_BAD_EXAMPLES = {
    "kdc": {
        "summary": "분야가 없거나 3개 초과·중복",
        "value": {"error": "invalid_input", "field": "kdc"},
    },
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
    response_description="추천 책 0~3권과 이유. 임베딩·LLM 장애는 200으로 돌려주고 필드로 알린다",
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
            "description": "정보나루 또는 예스24 전체 장애로 추천을 만들 수 없음",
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
