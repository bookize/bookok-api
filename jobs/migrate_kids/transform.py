"""키즈 Supabase → bookok-api 이관의 순수 변환 규칙(#52, docs/08-shared-db.md 2장).

DB를 모르는 함수만 둔다. 원본 행을 받아 대상 행(dict)과 대응표를 만든다.
오류 메시지에는 건수만 넣고 회원 값·id는 넣지 않는다.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

NICKNAME_MAX = 20
BOOK_INFO_KEYS: frozenset[str] = frozenset({"book_cover", "book_title", "book_isbn", "book_author"})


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


def _is_withdrawn(u: SourceUser) -> bool:
    return u.is_active is False or u.unlinked_at is not None


def plan_users(src: list[SourceUser]) -> UserPlan:
    """회원을 `users`·`user_consents` 행으로 바꾼다. 탈퇴 회원은 빼고 id만 모은다."""
    no_provider = sum(1 for u in src if not _is_withdrawn(u) and not u.providers)
    if no_provider:
        raise MigrationError(f"로그인 제공자 없는 회원 {no_provider}명")

    users: list[dict] = []
    consents: list[dict] = []
    withdrawn: set[UUID] = set()
    truncated = 0
    for u in src:
        if _is_withdrawn(u):
            withdrawn.add(u.id)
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
        if u.eula_agreed_at is not None:
            consents.append(
                {
                    "user_id": u.id,
                    "consent_type": "terms",
                    "version": "kids-legacy",
                    "app": "kids",
                    "agreed_at": u.eula_agreed_at,
                }
            )
    return UserPlan(
        users=users, consents=consents, withdrawn_ids=withdrawn, truncated_nicknames=truncated
    )
