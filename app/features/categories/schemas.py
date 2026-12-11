"""북콕 표준 카테고리 계약 (성인 앱 Hono의 `packages/shared/src/categories.ts` 이전).

내부 타입(Category)은 snake_case, API 스키마만 CamelModel.
"""

from pydantic import BaseModel, Field

from app.core.schema import CamelModel


class Category(BaseModel):
    code: str
    name: str


# ---- API 스키마 ----
class CategoryItem(CamelModel):
    code: str = Field(
        description="카테고리 코드. 독서 기록·도서의 `categoryCode`와 같은 값", examples=["NOVEL"]
    )
    name: str = Field(description="화면에 보여 줄 이름", examples=["소설"])


class CategoriesResponse(CamelModel):
    items: list[CategoryItem] = Field(description="표준 카테고리 15개. 순서가 화면 노출 순서")
