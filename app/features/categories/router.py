from fastapi import APIRouter

from . import service
from .schemas import CategoriesResponse

router = APIRouter(prefix="/api")

_DESCRIPTION = """\
북콕 표준 카테고리 15개를 노출 순서대로 돌려준다. 인증이 필요 없다.

독서 기록·도서의 `categoryCode`는 여기 `code` 중 하나다. 예스24 분류는 서버가 이 15개로 매핑한다.
"""


@router.get(
    "/categories",
    response_model=CategoriesResponse,
    tags=["카테고리"],
    summary="표준 카테고리 목록",
    description=_DESCRIPTION,
    response_description="표준 카테고리 15개(화면 노출 순서)",
)
async def get_categories() -> CategoriesResponse:
    return service.list_categories()
