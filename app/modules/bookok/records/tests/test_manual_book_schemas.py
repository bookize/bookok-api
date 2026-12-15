"""직접 입력 도서 등록 검증(#56 결정): 제목 필수, 저자·카테고리 선택, 쪽수 안 받음."""

import pytest
from pydantic import ValidationError

from app.modules.bookok.records.schemas import (
    AUTHOR_MAX_LENGTH,
    AUTHORS_MAX_COUNT,
    TITLE_MAX_LENGTH,
    CreateManualBookRequest,
)


def manual(**body):
    return CreateManualBookRequest.model_validate(body)


def fields(exc: pytest.ExceptionInfo[ValidationError]) -> set[str]:
    return {str(e["loc"][0]) for e in exc.value.errors()}


# ---- 제목 ----


def test_title_only_is_enough_and_defaults_apply() -> None:
    book = manual(title="우리 동네 그림책")
    assert book.model_dump() == {"title": "우리 동네 그림책", "authors": None, "category": "ETC"}


def test_title_is_trimmed() -> None:
    assert manual(title="  우리 동네 그림책\n").title == "우리 동네 그림책"


def test_title_length_limit_matches_db_check() -> None:
    assert manual(title="가" * TITLE_MAX_LENGTH).title == "가" * 300
    with pytest.raises(ValidationError) as exc:
        manual(title="가" * (TITLE_MAX_LENGTH + 1))
    assert fields(exc) == {"title"}


@pytest.mark.parametrize("title", ["", "   ", "\n\t", None, 123, ["제목"]])
def test_title_missing_blank_or_not_a_string_is_rejected(title) -> None:
    with pytest.raises(ValidationError) as exc:
        manual(title=title)
    assert fields(exc) == {"title"}


def test_title_is_required() -> None:
    with pytest.raises(ValidationError) as exc:
        manual(authors=["저자"])
    assert fields(exc) == {"title"}


# ---- 저자 ----


@pytest.mark.parametrize(
    "given", [{}, {"authors": None}, {"authors": []}], ids=["omit", "null", "[]"]
)
def test_no_authors_is_stored_as_none(given) -> None:
    assert manual(title="책", **given).authors is None


def test_authors_are_trimmed_and_keep_order() -> None:
    assert manual(title="책", authors=[" 홍길동 ", "김철수"]).authors == ["홍길동", "김철수"]


def test_authors_count_limit() -> None:
    names = [f"저자{i}" for i in range(AUTHORS_MAX_COUNT)]
    assert manual(title="책", authors=names).authors == names
    with pytest.raises(ValidationError) as exc:
        manual(title="책", authors=[*names, "열한 번째"])
    assert fields(exc) == {"authors"}


def test_author_name_length_limit() -> None:
    assert manual(title="책", authors=["가" * AUTHOR_MAX_LENGTH]).authors == ["가" * 100]
    with pytest.raises(ValidationError) as exc:
        manual(title="책", authors=["가" * (AUTHOR_MAX_LENGTH + 1)])
    assert fields(exc) == {"authors"}


@pytest.mark.parametrize(
    "authors",
    [[""], ["  "], ["홍길동", ""], "홍길동", [1], [None], "홍길동, 김철수"],
    ids=["empty-name", "blank-name", "one-blank", "string", "number", "null-item", "csv"],
)
def test_blank_or_malformed_authors_are_rejected(authors) -> None:
    with pytest.raises(ValidationError) as exc:
        manual(title="책", authors=authors)
    assert fields(exc) == {"authors"}


# ---- 카테고리 ----


@pytest.mark.parametrize("given", [{}, {"category": None}], ids=["omit", "null"])
def test_unselected_category_is_etc(given) -> None:
    assert manual(title="책", **given).category == "ETC"


def test_standard_category_is_kept() -> None:
    assert manual(title="책", category="COMICS").category == "COMICS"


@pytest.mark.parametrize("category", ["", "comics", "NOT_A_CATEGORY", 1, ["NOVEL"]])
def test_unknown_category_is_rejected(category) -> None:
    with pytest.raises(ValidationError) as exc:
        manual(title="책", category=category)
    assert fields(exc) == {"category"}


# ---- 쪽수·기타 ----


def test_page_count_is_not_accepted() -> None:
    """쪽수·표지는 저장하지 않으므로 보내도 버린다(알 수 없는 필드는 모두 무시한다)."""
    book = manual(title="책", pageCount=320, page_count=320, coverUrl="https://example.com/c.jpg")
    assert set(book.model_dump()) == {"title", "authors", "category"}


def test_openapi_schema_requires_only_title() -> None:
    schema = CreateManualBookRequest.model_json_schema(by_alias=True)
    assert schema["required"] == ["title"]
    assert schema["properties"]["category"]["default"] == "ETC"
