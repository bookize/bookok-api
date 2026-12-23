"""키즈 Supabase 이관의 순수 변환 시험(#52). DB 없이 돈다. 값은 모두 가짜."""

from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from jobs.migrate_kids.transform import (
    MigrationError,
    SourceBook,
    SourceUser,
    age_group,
    dedupe_scraps,
    is_book_code,
    is_isbn13,
    plan_books,
    plan_users,
    strip_book_info,
)

T1 = datetime(2025, 1, 1, tzinfo=UTC)
T2 = datetime(2025, 2, 1, tzinfo=UTC)


def src_user(**over) -> SourceUser:
    base = SourceUser(
        id=uuid4(),
        created_at=T1,
        providers=[("google", T1)],
        nickname="별",
        is_admin=False,
        role="user",
        favorite_libraries=[],
        is_active=True,
        unlinked_at=None,
        eula_agreed_at=None,
        has_profile=True,
    )
    return replace(base, **over)


def test_user_keeps_id_and_takes_first_identity_as_provider():
    u = src_user(providers=[("google", T2), ("email", T1)])
    plan = plan_users([u])
    assert plan.users == [
        {
            "id": u.id,
            "created_at": u.created_at,
            "firebase_uid": None,
            "nickname": "별",
            "auth_provider": "email",
            "is_admin": False,
            "favorite_libraries": [],
            "deleted_at": None,
        }
    ]


def test_withdrawn_users_are_left_out_and_listed():
    a, b = src_user(is_active=False), src_user(unlinked_at=T1)
    plan = plan_users([a, b])
    assert plan.users == []
    assert plan.withdrawn_ids == {a.id, b.id}


def test_member_who_already_requested_deletion_is_left_out_and_listed():
    gone, kept = src_user(), src_user()
    plan = plan_users([gone, kept], deletion_requested={gone.id})
    assert [u["id"] for u in plan.users] == [kept.id]
    assert plan.withdrawn_ids == {gone.id}
    assert plan.deletion_requested == 1


def test_nickname_over_20_is_cut_and_counted_and_blank_becomes_none():
    plan = plan_users([src_user(nickname="가" * 25), src_user(nickname="  ")])
    assert [r["nickname"] for r in plan.users] == ["가" * 20, None]
    assert plan.truncated_nicknames == 1


def test_user_without_profile_is_kept_with_empty_profile_fields():
    plan = plan_users([src_user(has_profile=False, nickname=None, is_admin=None, role=None)])
    assert plan.users[0]["nickname"] is None
    assert plan.users[0]["is_admin"] is False


def test_admin_role_or_flag_makes_admin():
    plan = plan_users([src_user(is_admin=True), src_user(role="admin", is_admin=False)])
    assert [r["is_admin"] for r in plan.users] == [True, True]


def test_eula_becomes_one_kids_legacy_community_consent():
    plan = plan_users([src_user(eula_agreed_at=T1), src_user(eula_agreed_at=None)])
    assert plan.consents == [
        {
            "user_id": plan.users[0]["id"],
            "consent_type": "kids_community",
            "version": "kids-legacy",
            "app": "kids",
            "agreed_at": T1,
        }
    ]


def test_user_without_identity_stops_the_migration():
    with pytest.raises(MigrationError, match="로그인 제공자 없는 회원 1명"):
        plan_users([src_user(providers=[])])


def book(
    id: int,
    bookid: str,
    *,
    category: str | None = None,
    title: str = "책",
    author: str | None = None,
) -> SourceBook:
    return SourceBook(id=id, bookid=bookid, category=category, title=title, author=author)


def test_isbn13_check():
    assert is_isbn13("9788901234567")
    assert is_isbn13("9791234567890")
    assert not is_isbn13("1234567890123")
    assert not is_isbn13("978890123456")
    assert not is_isbn13(None)


def test_isbn_book_keeps_only_isbn_and_mapped_category():
    plan = plan_books(
        [book(1, "9788901234567", category="국내도서>어린이>동화/명작/고전>외국창작동화")], []
    )
    assert plan.isbn_books == {1: ("9788901234567", "CHILD_YA")}
    assert plan.manual_books == {}


def test_unreferenced_non_isbn_book_is_dropped():
    plan = plan_books([book(2, "A001")], [])
    assert plan.dropped == 1
    assert plan.manual_books == {}


def test_non_isbn_book_becomes_one_manual_copy_per_referencing_user():
    u1, u2 = uuid4(), uuid4()
    plan = plan_books(
        [book(3, "M-1234", title="우리 책", author="홍길동")], [(3, u1), (3, u1), (3, u2)]
    )
    assert set(plan.manual_books) == {(3, u1), (3, u2)}
    assert plan.manual_books[(3, u1)] == {
        "isbn13": None,
        "title": "우리 책",
        "authors": ["홍길동"],
        "category_code": "ETC",
        "created_by": u1,
    }


def test_manual_book_without_author_has_no_authors():
    plan = plan_books([book(5, "X", author="  ")], [(5, uuid4())])
    assert next(iter(plan.manual_books.values()))["authors"] is None


def test_manual_title_is_cut_to_300():
    plan = plan_books([book(4, "X", title="가" * 301)], [(4, uuid4())])
    assert len(next(iter(plan.manual_books.values()))["title"]) == 300


def test_referenced_manual_book_without_title_stops_the_migration():
    with pytest.raises(MigrationError, match="제목 없는 직접 입력 도서 1권"):
        plan_books([book(6, "X", title=" ")], [(6, uuid4())])


def test_observation_loses_book_info_keys_only():
    assert strip_book_info({"interest": 3, "book_title": "t", "book_isbn": "i"}) == {"interest": 3}
    assert strip_book_info(None) is None
    assert strip_book_info([1]) == [1]


def test_duplicate_scraps_keep_the_earliest():
    u, b = uuid4(), uuid4()
    rows = [
        {"user_id": u, "book_id": b, "created_at": T2},
        {"user_id": u, "book_id": b, "created_at": T1},
    ]
    assert dedupe_scraps(rows) == [{"user_id": u, "book_id": b, "created_at": T1}]


def test_book_code_is_any_13_digit_number():
    assert is_book_code("9788901234567")
    assert is_book_code("8801234567890")
    assert not is_book_code("880123456789")
    assert not is_book_code("A001")
    assert not is_book_code(None)


def test_13_digit_non_isbn_code_is_kept_as_number_only_book():
    """ISBN 대신 상품 바코드(880…)를 쓰는 책(놀이책 등)은 예스24 제목 없이 번호만 남긴다."""
    plan = plan_books(
        [
            book(
                7, "8801234567890", category="국내도서>유아>놀이책>유아 놀이책 기타", title="놀이책"
            )
        ],
        [(7, uuid4())],
    )
    assert plan.isbn_books == {7: ("8801234567890", "CHILD_YA")}
    assert plan.manual_books == {}


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("영아", "영아"),
        (" 초등고학년 ", "초등고학년"),
        ("child", None),
        ("", None),
        (None, None),
        (3, None),
    ],
)
def test_child_type_becomes_age_group_only_for_app_values(source, expected):
    assert age_group(source) == expected
