"""표준 카테고리 목록. 코드표는 app/core/categories.py가 기준이다."""

from app.core.categories import CATEGORIES

from .schemas import CategoriesResponse, CategoryItem


def list_categories() -> CategoriesResponse:
    return CategoriesResponse(items=[CategoryItem(code=c.code, name=c.name) for c in CATEGORIES])
