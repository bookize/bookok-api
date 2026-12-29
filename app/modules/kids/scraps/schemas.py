"""찜 API 스키마(/api/v1/kids/scraps). 찜은 자녀가 아니라 회원(부모) 단위다(옛 앱과 같다)."""

from datetime import datetime
from typing import Annotated

from pydantic import Field, StringConstraints

from app.core.schema import CamelModel
from app.modules.kids.books import KidsBook

LIST_DEFAULT_LIMIT = 30
LIST_MAX_LIMIT = 50  # 책마다 예스24를 조회한다(초당 10회)
ISBN13 = Annotated[str, StringConstraints(pattern=r"^\d{13}$")]


class ListScrapsQuery(CamelModel):
    limit: int = Field(LIST_DEFAULT_LIMIT, ge=1, le=LIST_MAX_LIMIT)
    cursor: str | None = None
    isbn13: ISBN13 | None = None
    """이 책을 찜했는지 확인할 때(책 상세 화면)"""


class ScrapItem(CamelModel):
    book: KidsBook
    created_at: datetime


class ScrapListResponse(CamelModel):
    items: list[ScrapItem]
    next_cursor: str | None
