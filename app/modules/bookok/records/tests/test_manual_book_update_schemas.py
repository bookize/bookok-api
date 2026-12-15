"""직접 입력 도서 수정 요청 검증(#72): 보낸 필드만 바꾸고, 제목·카테고리는 비울 수 없다."""

import pytest
from pydantic import ValidationError

from app.modules.bookok.records.schemas import UpdateManualBookRequest


def update(**body):
    return UpdateManualBookRequest.model_validate(body)


def fields(exc: pytest.ExceptionInfo[ValidationError]) -> set[str]:
    """오류가 난 필드 이름. 응답의 `field`와 같게, 목록 항목의 위치(숫자)는 건너뛴다."""
    return {
        next(str(p) for p in reversed(e["loc"]) if isinstance(p, str))
        for e in exc.value.errors()
        if e["loc"]
    }


def test_only_sent_fields_are_changed_with_column_names() -> None:
    assert update(title="새 제목").changes() == {"title": "새 제목"}
    assert update(category="ART").changes() == {"category_code": "ART"}
    assert update(authors=["홍길동"]).changes() == {"authors": ["홍길동"]}


def test_everything_can_change_at_once() -> None:
    req = update(title=" 새 제목 ", authors=["가", "나"], category="HISTORY")
    assert req.changes() == {
        "title": "새 제목",
        "authors": ["가", "나"],
        "category_code": "HISTORY",
    }


@pytest.mark.parametrize("authors", [None, []])
def test_authors_are_cleared_with_null_or_an_empty_list(authors) -> None:
    assert update(authors=authors).changes() == {"authors": None}


@pytest.mark.parametrize("body", [{"title": None}, {"category": None}])
def test_title_and_category_cannot_be_cleared(body) -> None:
    with pytest.raises(ValidationError) as exc:
        update(**body)
    assert fields(exc) == set(body)


@pytest.mark.parametrize(
    ("body", "field"),
    [
        ({"title": ""}, "title"),
        ({"title": "   "}, "title"),
        ({"title": "가" * 301}, "title"),
        ({"title": 123}, "title"),
        ({"category": "NOPE"}, "category"),
        ({"authors": ["가"] * 11}, "authors"),
        ({"authors": [""]}, "authors"),
        ({"authors": ["가" * 101]}, "authors"),
    ],
)
def test_bad_values_are_rejected(body, field) -> None:
    with pytest.raises(ValidationError) as exc:
        update(**body)
    assert field in fields(exc)


def test_title_limits_are_accepted() -> None:
    assert update(title="가" * 300).title == "가" * 300
    assert update(title="가").title == "가"


@pytest.mark.parametrize("body", [{}, {"unknown": 1}, {"isbn13": "9791141691370"}])
def test_nothing_to_change_is_rejected(body) -> None:
    with pytest.raises(ValidationError):
        update(**body)
