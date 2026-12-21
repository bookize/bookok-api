"""문해력 진단 API(/api/v1/kids/children/{child_id}/literacy/*). `KIDS_CLOUDSQL_ENABLED` 전에는 503.

키즈 Edge `literacy-test`의 start·check·submit과 앱의 진단 이력 직접 조회를 대신한다. 로그인한
부모의 내 자녀만 진단한다. 세션 토큰 서명 키(`KIDS_LITERACY_SESSION_SECRET`)가 없으면 503이다.
자녀 이름·답·점수·총평은 로그에 남기지 않는다.
"""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse

from app.core.auth import CurrentUser
from app.core.errors import ErrorResponse, InvalidField, InvalidInputError, RateLimitedError
from app.core.ratelimit import user_rate_limit
from app.modules.kids import store
from app.modules.kids.cursor import InvalidCursor

from . import service
from .repository import AlreadySubmitted
from .schemas import (
    Assessment,
    AssessmentListResponse,
    CheckWordRequest,
    CheckWordResponse,
    ListAssessmentsQuery,
    StartSessionRequest,
    StartSessionResponse,
    SubmitRequest,
)
from .session import InvalidSession

router = APIRouter(tags=["kids"], dependencies=[Depends(store.require_cloudsql)])

# 키즈 Edge와 같은 한도(회원당 10분). 제출은 예스24·AI를 부른다
_WINDOW = 10 * 60
_START_LIMIT = Depends(user_rate_limit("kids_literacy_start", 20, _WINDOW))
_CHECK_LIMIT = Depends(user_rate_limit("kids_literacy_check", 120, _WINDOW))
_SUBMIT_LIMIT = Depends(user_rate_limit("kids_literacy_submit", 10, _WINDOW))

_NOT_FOUND = "자녀가 없거나 내 자녀가 아님(not_found)"
_COMMON: dict[int | str, dict[str, Any]] = {
    400: {"model": InvalidInputError, "description": "입력 검증 실패"},
    401: {"model": ErrorResponse, "description": "로그인 또는 App Check 토큰이 없거나 잘못됨"},
    403: {"model": ErrorResponse, "description": "탈퇴 유예 중이거나 허용되지 않은 앱"},
    404: {"model": ErrorResponse, "description": _NOT_FOUND},
    503: {"model": ErrorResponse, "description": "키즈 데이터 저장소를 쓸 수 없음"},
}
_LIMITED = {429: {"model": RateLimitedError, "description": "요청 제한(회원당 10분 기준)"}}
_INVALID_SESSION = {
    "model": ErrorResponse,
    "description": "입력 검증 실패, 세션 토큰이 맞지 않거나 만료됨(invalid_session)",
}

BASE = "/children/{child_id}/literacy"


def _error(status: int, code: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": code})


@router.post(
    f"{BASE}/sessions",
    status_code=201,
    response_model=StartSessionResponse,
    dependencies=[_START_LIMIT],
    responses={
        **_COMMON,
        **_LIMITED,
        404: {
            "model": ErrorResponse,
            "description": f"{_NOT_FOUND}, 이 학년의 지문이 없음(passage_not_found)",
        },
        503: {
            "model": ErrorResponse,
            "description": "키즈 데이터 저장소를 쓸 수 없음, 지문 문항이 영역을 다 갖추지 못함"
            "(questions_not_ready)",
        },
    },
    summary="문해력 진단 시작",
)
async def start_session(
    child_id: int, req: StartSessionRequest, user: CurrentUser
) -> StartSessionResponse | JSONResponse:
    """지문 하나와 검수된 문항을 낸다(최근 10회에 푼 지문은 되도록 빼고, 자녀 관심사 우선).

    정답·근거·해설은 주지 않는다. 보기는 세션마다 섞인다. `sessionToken`을 확인·제출에 보낸다.
    """
    try:
        return await service.start(user.id, child_id, req.grade_level)
    except service.ChildNotFound:
        return _error(404, "not_found")
    except service.PassageNotFound:
        return _error(404, "passage_not_found")
    except service.QuestionsNotReady:
        return _error(503, "questions_not_ready")


@router.post(
    f"{BASE}/word-answers",
    response_model=CheckWordResponse,
    dependencies=[_CHECK_LIMIT],
    responses={**_COMMON, **_LIMITED, 400: _INVALID_SESSION},
    summary="낱말 문항 답 확인",
)
async def check_word(
    child_id: int, req: CheckWordRequest, user: CurrentUser
) -> CheckWordResponse | JSONResponse:
    """낱말 퀴즈 한 문항의 정답·해설. 첫 답만 인정하고, 다시 보내면 처음 답으로 알려 준다."""
    try:
        return await service.check_word(user.id, child_id, req)
    except (InvalidSession, service.QuestionNotInSession):
        return _error(400, "invalid_session")
    except service.ChildNotFound:
        return _error(404, "not_found")


@router.post(
    f"{BASE}/assessments",
    status_code=201,
    response_model=Assessment,
    dependencies=[_SUBMIT_LIMIT],
    responses={
        **_COMMON,
        **_LIMITED,
        400: _INVALID_SESSION,
        404: {
            "model": ErrorResponse,
            "description": f"{_NOT_FOUND}, 세션의 지문·문항을 더 쓸 수 없음(passage_not_found)",
        },
        409: {"model": ErrorResponse, "description": "이미 제출한 세션(already_submitted)"},
    },
    summary="문해력 진단 제출(채점·저장)",
)
async def submit(child_id: int, req: SubmitRequest, user: CurrentUser) -> Assessment | JSONResponse:
    """채점해 저장하고 결과를 돌려준다. 세션마다 한 번만 낼 수 있다.

    영역 점수는 정답 비율이고 총점은 네 영역의 평균이다. 낱말 문항은 확인 때 고정한 첫 답으로
    채점한다. 총평은 AI가 쓰고(실패하면 템플릿), 보완 도서는 예스24 키즈 분류 도서 최대 3권이다.
    """
    try:
        return await service.submit(user.id, child_id, req)
    except InvalidSession:
        return _error(400, "invalid_session")
    except service.ChildNotFound:
        return _error(404, "not_found")
    except service.PassageNotFound:
        return _error(404, "passage_not_found")
    except AlreadySubmitted:
        return _error(409, "already_submitted")


@router.get(
    f"{BASE}/assessments",
    response_model=AssessmentListResponse,
    responses=_COMMON,
    summary="자녀 문해력 진단 이력",
)
async def list_assessments(
    child_id: int, query: Annotated[ListAssessmentsQuery, Query()], user: CurrentUser
) -> AssessmentListResponse | JSONResponse:
    """최신순 커서(`limit` 기본 10·최대 30). 처방 도서 정보는 예스24에서 채운다."""
    try:
        page = await service.list_page(user.id, child_id, query)
    except InvalidCursor:
        raise InvalidField("cursor") from None
    except service.ChildNotFound:
        return _error(404, "not_found")
    return AssessmentListResponse(items=page.items, next_cursor=page.next_cursor)
