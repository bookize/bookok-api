from fastapi import APIRouter

from app.core.errors import ErrorResponse, InvalidInputError

from . import service
from .schemas import RecommendRequest, RecommendResponse

router = APIRouter(prefix="/api")


@router.post(
    "/recommendations",
    response_model=RecommendResponse,
    responses={
        400: {"model": InvalidInputError, "description": "입력 검증 실패"},
        503: {"model": ErrorResponse, "description": "외부 API 장애"},
    },
)
async def create_recommendation(req: RecommendRequest) -> RecommendResponse:
    return await service.recommend(req)
