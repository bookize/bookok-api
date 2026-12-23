"""키즈 Supabase → bookok-api 이관의 순수 변환 규칙(#52, docs/08-shared-db.md 2장).

DB를 모르는 함수만 둔다. 원본 행을 받아 대상 행(dict)과 대응표를 만든다.
오류 메시지에는 건수만 넣고 회원 값·id는 넣지 않는다.
"""

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from app.integrations.yes24.categories import map_category

NICKNAME_MAX = 20
TITLE_MAX = 300
_ISBN13 = re.compile(r"^97[89][0-9]{10}$")
_BOOK_CODE = re.compile(r"^[0-9]{13}$")
BOOK_INFO_KEYS: frozenset[str] = frozenset({"book_cover", "book_title", "book_isbn", "book_author"})
# 키즈 앱의 children.type 값. 대상 kids.children.age_group의 CHECK(0011)와 같다
AGE_GROUPS: frozenset[str] = frozenset({"영아", "유아", "초등저학년", "초등고학년"})


class MigrationError(Exception):
    """계속할 수 없는 원본. 메시지는 건수만 담는다."""


@dataclass(frozen=True)
class SourceUser:
    id: UUID
    created_at: datetime
    providers: list[tuple[str, datetime]]  # auth.identities의 (provider, created_at)
    nickname: str | None
    is_admin: bool | None
    role: str | None
    favorite_libraries: Any
    is_active: bool | None
    unlinked_at: datetime | None
    eula_agreed_at: datetime | None
    has_profile: bool


@dataclass(frozen=True)
class UserPlan:
    users: list[dict]
    consents: list[dict]
    withdrawn_ids: set[UUID]
    truncated_nicknames: int
    deletion_requested: int = 0


def _is_withdrawn(u: SourceUser) -> bool:
    return u.is_active is False or u.unlinked_at is not None


def plan_users(src: list[SourceUser], deletion_requested: set[UUID] = frozenset()) -> UserPlan:
    """회원을 `users`·`user_consents` 행으로 바꾼다. 탈퇴 회원은 빼고 id만 모은다.

    `deletion_requested`는 공용 API에서 이미 탈퇴해 대상 DB의 삭제 목록(`account_deletion_tasks`)에
    오른 회원이다. Supabase 계정이 아직 덤프에 남아 있어도 탈퇴 회원과 같이 옮기지 않는다.
    """

    def gone(u: SourceUser) -> bool:
        return _is_withdrawn(u) or u.id in deletion_requested

    no_provider = sum(1 for u in src if not gone(u) and not u.providers)
    if no_provider:
        raise MigrationError(f"로그인 제공자 없는 회원 {no_provider}명")

    users: list[dict] = []
    consents: list[dict] = []
    withdrawn: set[UUID] = set()
    truncated = 0
    requested = 0
    for u in src:
        if gone(u):
            withdrawn.add(u.id)
            requested += not _is_withdrawn(u)
            continue
        nickname = (u.nickname or "").strip() or None
        if nickname is not None and len(nickname) > NICKNAME_MAX:
            nickname = nickname[:NICKNAME_MAX]
            truncated += 1
        provider = min(u.providers, key=lambda p: p[1])[0]
        users.append(
            {
                "id": u.id,
                "created_at": u.created_at,
                "firebase_uid": None,
                "nickname": nickname,
                "auth_provider": provider,
                "is_admin": bool(u.is_admin) or u.role == "admin",
                "favorite_libraries": [] if u.favorite_libraries is None else u.favorite_libraries,
                "deleted_at": None,
            }
        )
        # 옛 앱의 커뮤니티 이용 규약(아동 안전 가이드라인) 동의 시각(#50 7번, 0013)
        if u.eula_agreed_at is not None:
            consents.append(
                {
                    "user_id": u.id,
                    "consent_type": "kids_community",
                    "version": "kids-legacy",
                    "app": "kids",
                    "agreed_at": u.eula_agreed_at,
                }
            )
    return UserPlan(
        users=users,
        consents=consents,
        withdrawn_ids=withdrawn,
        truncated_nicknames=truncated,
        deletion_requested=requested,
    )


def is_isbn13(value: str | None) -> bool:
    return value is not None and _ISBN13.match(value) is not None


def is_book_code(value: str | None) -> bool:
    """번호만 남기는 도서인가: ISBN13, 또는 ISBN 대신 쓰는 13자리 상품 바코드(놀이책의 880… 등).

    키즈 앱은 예스24 검색 결과의 번호·제목을 그대로 저장했다. 13자리 번호면 예스24 상품으로 보고
    제목을 저장하지 않는다(약관). 대상 `books.isbn13`은 13자리 숫자를 받는다.
    """
    return value is not None and _BOOK_CODE.match(value) is not None


@dataclass(frozen=True)
class SourceBook:
    id: int
    bookid: str
    category: str | None
    title: str
    author: str | None


@dataclass(frozen=True)
class BookPlan:
    isbn_books: dict[int, tuple[str, str]]  # 옛 id → (13자리 번호, category_code)
    manual_books: dict[tuple[int, UUID], dict]  # (옛 id, 회원) → 대상 행(id 없음)
    dropped: int  # 아무도 참조하지 않아 버린 ISBN 아닌 도서


def plan_books(books: list[SourceBook], refs: list[tuple[int, UUID]]) -> BookPlan:
    """도서를 ISBN 도서와 회원별 직접 입력 도서 사본으로 나눈다.

    `refs`는 기록·찜의 `(book_id, user_id)`. 직접 입력 도서는 만든 회원만 참조할 수 있어
    (`books` owner CHECK·RLS) 참조하는 회원마다 사본을 만든다.
    """
    users_by_book: dict[int, list[UUID]] = {}
    for book_id, user_id in refs:
        users = users_by_book.setdefault(book_id, [])
        if user_id not in users:
            users.append(user_id)

    isbn_books: dict[int, tuple[str, str]] = {}
    manual_books: dict[tuple[int, UUID], dict] = {}
    dropped = 0
    untitled = 0
    for b in books:
        bookid = (b.bookid or "").strip()
        if is_book_code(bookid):
            isbn_books[b.id] = (bookid, map_category(b.category))
            continue
        users = users_by_book.get(b.id, [])
        if not users:
            dropped += 1
            continue
        title = (b.title or "").strip()[:TITLE_MAX]
        if not title:
            untitled += 1
            continue
        author = (b.author or "").strip()
        for user_id in users:
            manual_books[(b.id, user_id)] = {
                "isbn13": None,
                "title": title,
                "authors": [author] if author else None,
                "category_code": map_category(b.category),
                "created_by": user_id,
            }
    if untitled:
        raise MigrationError(f"제목 없는 직접 입력 도서 {untitled}권")
    return BookPlan(isbn_books=isbn_books, manual_books=manual_books, dropped=dropped)


def strip_book_info(observation: Any) -> Any:
    """`observation_data`에서 외부 도서 정보 키(예스24 스냅샷)를 뺀다. dict가 아니면 그대로."""
    if not isinstance(observation, dict):
        return observation
    return {k: v for k, v in observation.items() if k not in BOOK_INFO_KEYS}


def dedupe_scraps(rows: list[dict]) -> list[dict]:
    """`(user_id, book_id)`마다 `created_at`이 가장 이른 찜만 남긴다."""
    earliest: dict[tuple[UUID, UUID], dict] = {}
    for row in rows:
        key = (row["user_id"], row["book_id"])
        if key not in earliest or row["created_at"] < earliest[key]["created_at"]:
            earliest[key] = row
    return list(earliest.values())


def age_group(source_type: Any) -> str | None:
    """원본 `children.type` → `age_group`. 키즈 앱의 네 값이 아니면 None(API가 생년월일로 계산)."""
    if isinstance(source_type, str) and source_type.strip() in AGE_GROUPS:
        return source_type.strip()
    return None
