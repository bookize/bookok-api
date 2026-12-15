"""기록 입력 검증: Hono `packages/shared`의 records.test.ts와 record-api 규칙을 재현한다."""

from datetime import UTC, date, datetime
from uuid import UUID

import pytest
from pydantic import ValidationError

from app.core.dates import today_kst
from app.modules.bookok.records import schemas
from app.modules.bookok.records.cursor import InvalidCursor, decode_cursor, encode_cursor
from app.modules.bookok.records.schemas import (
    CreateRecordRequest,
    ListRecordsQuery,
    UpdateRecordRequest,
)

ISBN = "9791141691370"


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch):
    monkeypatch.setattr(schemas, "today_kst", lambda: date(2026, 12, 11))


def create(**over):
    body = {"isbn13": ISBN, "readDate": "2026-12-01", "rating": 4}
    body.update(over)
    return CreateRecordRequest.model_validate(body)


def fields(exc: pytest.ExceptionInfo[ValidationError]) -> set[str]:
    return {str(e["loc"][-1]) for e in exc.value.errors()}


# ---- 평점 ----


@pytest.mark.parametrize("rating", [0.5, 1, 3.5, 5, 5.0])
def test_rating_ok(rating) -> None:
    assert create(rating=rating).rating == rating


@pytest.mark.parametrize("rating", [0, 0.3, 5.5, 4.25, -1, "4", True, None, float("nan")])
def test_rating_rejected(rating) -> None:
    with pytest.raises(ValidationError) as exc:
        create(rating=rating)
    assert fields(exc) == {"rating"}


# ---- 날짜 ----


def test_today_kst_is_allowed_and_tomorrow_is_not() -> None:
    assert create(readDate="2026-12-11").read_date == date(2026, 12, 11)
    with pytest.raises(ValidationError):
        create(readDate="2026-12-12")


@pytest.mark.parametrize(
    "value",
    [
        "2999-01-01",
        "2026-02-30",
        "2026-13-01",
        "26-01-01",
        "2026/01/01",
        "20260101",
        "",
        20260101,
        None,
    ],
)
def test_bad_dates_rejected(value) -> None:
    with pytest.raises(ValidationError) as exc:
        create(readDate=value)
    assert fields(exc) == {"readDate"}


def test_leap_day() -> None:
    assert create(readDate="2024-02-29").read_date == date(2024, 2, 29)
    with pytest.raises(ValidationError):
        create(readDate="2025-02-29")


def test_real_clock_midnight_boundary_uses_kst() -> None:
    # UTC 15:00은 KST로 다음 날이다. 같은 시각의 today_kst가 그 날짜를 돌려준다.
    assert today_kst(datetime(2026, 12, 31, 15, 0, tzinfo=UTC)) == date(2027, 1, 1)


# ---- 후기 ----


def test_blank_review_becomes_none() -> None:
    assert create(review="   ").review is None
    assert create(review="").review is None
    assert create(review=None).review is None
    assert create().review is None


def test_review_is_trimmed_and_limited() -> None:
    assert create(review="  좋았다 ").review == "좋았다"
    assert create(review="가" * 2000).review == "가" * 2000
    with pytest.raises(ValidationError) as exc:
        create(review="가" * 2001)
    assert fields(exc) == {"review"}
    assert create(review=" " + "가" * 2000 + " ").review == "가" * 2000  # 자른 뒤 길이 기준


def test_review_must_be_string() -> None:
    with pytest.raises(ValidationError):
        create(review=123)


# ---- 카테고리·ISBN ----


def test_category_override() -> None:
    assert create(categoryOverride="HISTORY").category_override == "HISTORY"
    assert create().category_override is None
    with pytest.raises(ValidationError) as exc:
        create(categoryOverride="HISTORIES")
    assert fields(exc) == {"categoryOverride"}


@pytest.mark.parametrize("isbn", ["123", "97911416913700", "979114169137X", ""])
def test_isbn13_format(isbn) -> None:
    # isbn13이 null인 경우는 "책 지정" 규칙(아래 test_exactly_one_of_isbn_and_book_id)이 다룬다
    with pytest.raises(ValidationError) as exc:
        create(isbn13=isbn)
    assert fields(exc) == {"isbn13"}


def test_snake_case_names_also_accepted_but_camel_is_the_contract() -> None:
    req = CreateRecordRequest.model_validate(
        {"isbn13": ISBN, "read_date": "2026-12-01", "rating": 4}
    )
    assert req.read_date == date(2026, 12, 1)


# ---- 수정 ----


def test_update_only_changes_sent_fields() -> None:
    req = UpdateRecordRequest.model_validate({"rating": 3.5})
    assert req.changes() == {"rating": 3.5}


def test_update_clears_review_and_category_with_null_or_blank() -> None:
    req = UpdateRecordRequest.model_validate({"review": None, "categoryOverride": None})
    assert req.changes() == {"review": None, "category_override": None}
    assert UpdateRecordRequest.model_validate({"review": "  "}).changes() == {"review": None}


def test_update_can_change_everything_at_once() -> None:
    req = UpdateRecordRequest.model_validate(
        {"readDate": "2026-12-02", "rating": 5, "review": "다시 읽음", "categoryOverride": "ART"}
    )
    assert req.changes() == {
        "read_date": date(2026, 12, 2),
        "rating": 5,
        "review": "다시 읽음",
        "category_override": "ART",
    }


def test_update_empty_body_rejected() -> None:
    with pytest.raises(ValidationError):
        UpdateRecordRequest.model_validate({})


@pytest.mark.parametrize("body", [{"readDate": None}, {"rating": None}])
def test_update_cannot_clear_date_or_rating(body) -> None:
    with pytest.raises(ValidationError) as exc:
        UpdateRecordRequest.model_validate(body)
    assert fields(exc) == set(body)


def test_update_validates_values_like_create() -> None:
    for body in ({"rating": 4.25}, {"readDate": "2999-01-01"}, {"categoryOverride": "X"}):
        with pytest.raises(ValidationError):
            UpdateRecordRequest.model_validate(body)


def test_update_ignores_unknown_fields_without_counting_them() -> None:
    with pytest.raises(ValidationError):  # 알 수 없는 키만 있으면 바꿀 내용이 없다
        UpdateRecordRequest.model_validate({"isbn13": ISBN})


# ---- 목록 쿼리 ----


def test_list_query_defaults() -> None:
    q = ListRecordsQuery()
    assert (q.year, q.month, q.category, q.limit, q.cursor) == (None, None, None, 30, None)


def test_list_query_month_requires_year() -> None:
    assert ListRecordsQuery(year=2026, month=3).month == 3
    assert ListRecordsQuery(year=2026).month is None
    with pytest.raises(ValidationError):
        ListRecordsQuery(month=3)


@pytest.mark.parametrize(
    "bad",
    [
        {"year": 1899},
        {"year": 2101},
        {"year": 2026, "month": 0},
        {"year": 2026, "month": 13},
        {"limit": 0},
        {"limit": 51},
        {"category": "NOPE"},
        {"cursor": "x" * 101},
    ],
)
def test_list_query_bounds(bad) -> None:
    with pytest.raises(ValidationError):
        ListRecordsQuery(**bad)


def test_list_query_accepts_string_numbers_from_query_string() -> None:
    q = ListRecordsQuery.model_validate({"year": "2026", "month": "3", "limit": "50"})
    assert (q.year, q.month, q.limit) == (2026, 3, 50)


# ---- 커서 ----

RID = UUID("7d0d3c1e-4b0a-4f5e-9a4f-3f1b2c3d4e5f")


def test_cursor_round_trip() -> None:
    cursor = encode_cursor(date(2026, 3, 31), RID)
    assert "=" not in cursor
    assert decode_cursor(cursor) == (date(2026, 3, 31), RID)


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "!!!",
        "bm90LWEtY3Vyc29y",
        "MjAyNi0wMy0zMXxub3QtYS11dWlk",
        "MjAyNi0wMi0zMHw3ZDBkM2MxZS00YjBhLTRmNWUtOWE0Zi0zZjFiMmMzZDRlNWY",
    ],
)
def test_cursor_rejects_garbage(bad) -> None:
    with pytest.raises(InvalidCursor):
        decode_cursor(bad)


# ---- 책 지정(isbn13 또는 bookId 중 하나) ----

BOOK_ID = "6f1c2a3e-8b4d-4e5f-9a7b-1c2d3e4f5a6b"


def test_book_is_given_by_isbn_or_book_id() -> None:
    assert create().book_id is None
    by_id = CreateRecordRequest.model_validate(
        {"bookId": BOOK_ID, "readDate": "2026-12-01", "rating": 4}
    )
    assert by_id.isbn13 is None
    assert by_id.book_id == UUID(BOOK_ID)


@pytest.mark.parametrize(
    "book",
    [{}, {"isbn13": ISBN, "bookId": BOOK_ID}, {"isbn13": None, "bookId": None}],
    ids=["neither", "both", "both-null"],
)
def test_exactly_one_of_isbn_and_book_id(book) -> None:
    with pytest.raises(ValidationError):
        CreateRecordRequest.model_validate({"readDate": "2026-12-01", "rating": 4, **book})


def test_malformed_book_id_is_rejected() -> None:
    with pytest.raises(ValidationError) as exc:
        CreateRecordRequest.model_validate(
            {"bookId": "not-a-uuid", "readDate": "2026-12-01", "rating": 4}
        )
    assert fields(exc) == {"bookId"}


# ---- 옛 앱(Hono) 테스트에서 옮긴 경계 케이스 ----


@pytest.mark.parametrize("rating", [4.3, 0.7, 2.9, 1.01])
def test_rating_not_on_half_steps_is_rejected(rating) -> None:
    with pytest.raises(ValidationError) as exc:
        create(rating=rating)
    assert fields(exc) == {"rating"}


@pytest.mark.parametrize("day", ["2024-02-29", "2020-02-29", "2000-02-29"])
def test_leap_day_is_a_valid_date(day) -> None:
    assert create(readDate=day).read_date == date.fromisoformat(day)


@pytest.mark.parametrize("day", ["2027-02-29", "2026-02-29", "1900-02-29", "2026-04-31"])
def test_nonexistent_calendar_day_is_rejected(day) -> None:
    with pytest.raises(ValidationError) as exc:
        create(readDate=day)
    assert fields(exc) == {"readDate"}
