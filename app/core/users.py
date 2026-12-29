"""통합 회원(`users`)과 로그인 토큰으로 회원 찾기·만들기(docs/design.md '인증').

모든 기능이 쓰므로 core에 둔다(기능끼리 import하지 않는다). 회원 id는 로그에 남기지 않는다.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal
from uuid import UUID, uuid4

from sqlalchemy import Boolean, CheckConstraint, DateTime, Integer, Text, Uuid, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, JsonB

TokenKind = Literal["firebase", "supabase"]
DeletionTarget = Literal["firebase", "supabase"]

# 탈퇴 요청 뒤 복구할 수 있는 기간. 지나면 삭제 작업(jobs/delete_accounts.py)이 회원 행을 지운다
DELETION_GRACE = timedelta(days=7)
# 외부 계정 삭제를 끝낸 뒤 목록에 남겨 두는 기간. Firebase ID 토큰·Supabase 액세스 토큰의 수명
# (1시간)보다 넉넉히 길어야 한다
DELETION_TASK_KEEP = timedelta(days=1)


class User(Base):
    """회원 1명. 이관 회원은 id가 Supabase auth.users.id와 같다(#47 결정 2).

    이메일·이름·전화번호 같은 개인정보 컬럼은 두지 않는다(이메일은 Firebase에만 있다).
    RLS를 걸지 않는다. 회원을 찾는 시점에는 아직 회원 id를 모르기 때문이다.
    """

    __tablename__ = "users"
    __table_args__ = (CheckConstraint("length(nickname) BETWEEN 1 AND 20", name="nickname"),)

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    # 전환기(#53 전) Supabase 토큰으로 만든 회원은 null. #53이 끝나면 NOT NULL로 바꾼다
    firebase_uid: Mapped[str | None] = mapped_column(Text, unique=True)
    nickname: Mapped[str | None] = mapped_column(Text)
    auth_provider: Mapped[str] = mapped_column(Text, nullable=False)
    is_admin: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    favorite_libraries: Mapped[Any | None] = mapped_column(JsonB)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    # 탈퇴 요청 시각. 7일 뒤 삭제 작업이 행을 지운다(연쇄 삭제)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AccountDeletionTask(Base):
    """회원 행을 지운 뒤 남은 외부 계정 삭제(docs/design.md '탈퇴와 삭제').

    삭제 작업이 회원 행 삭제와 같은 트랜잭션에서 넣는다. 외부 삭제에 실패하면 다음 실행에서 다시
    시도한다. 성공하면 바로 지우지 않고 `completed_at`만 기록했다가 `DELETION_TASK_KEEP`이 지나면
    지운다. 외부 계정을 지워도 이미 발급된 토큰은 만료(최대 1시간)까지 유효해서, 그동안 그 토큰으로
    회원이 새로 생기지 않게 하기 위해서다. 행이 있는 동안 그 계정의 토큰은 403 `account_deleted`.
    - firebase: subject는 Firebase uid
    - supabase: subject는 Supabase auth.users.id(이관 회원, #52 전)
    """

    __tablename__ = "account_deletion_tasks"
    __table_args__ = (CheckConstraint("target IN ('firebase', 'supabase')", name="target"),)

    target: Mapped[str] = mapped_column(Text, primary_key=True)
    subject: Mapped[str] = mapped_column(Text, primary_key=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    # 오류 종류만(응답 본문·회원 id는 넣지 않는다)
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


def deletion_targets(user_id: UUID, firebase_uid: str | None) -> list[tuple[DeletionTarget, str]]:
    """이 회원을 지울 때 함께 지울 외부 계정.

    - Firebase 계정이 있으면 Firebase
    - firebase_uid가 아직 없는 회원(Supabase로 들어온 이관 회원)도 Firebase에 uid = id로 미리
      가져와 둔 계정이 있을 수 있어(#53, `jobs/import_kids_firebase`) 그 uid를 지운다. 없으면
      삭제가 `USER_NOT_FOUND`로 성공한다
    - Supabase에도 계정이 있는 회원(firebase_uid가 없거나 Supabase id 그대로인 이관 회원)이면
      Supabase. 새로 가입한 Firebase 회원은 Supabase에 계정이 없다
    - 웹 카카오 로그인이 만든 회원(#119)도 uid = id지만 uuid5라 Supabase id(uuid4)와 구분된다.
      Supabase에 계정이 없으므로 Firebase만 지운다
    """
    targets: list[tuple[DeletionTarget, str]] = [("firebase", firebase_uid or str(user_id))]
    if firebase_uid is None or (canonical_uuid(firebase_uid) == user_id and user_id.version != 5):
        targets.append(("supabase", str(user_id)))
    return targets


@dataclass(frozen=True)
class TokenIdentity:
    """검증을 마친 로그인 토큰에서 회원 찾기에 쓰는 값만 꺼낸 것."""

    kind: TokenKind
    subject: str  # Firebase uid 또는 Supabase sub(auth.users.id)
    provider: str  # google, apple, kakao, email 등
    auth_time: datetime | None = None  # 마지막 로그인 시각(Firebase만, 탈퇴 재인증용)
    # 이 Firebase 계정에 연결된 로그인 방법 전부(google, apple 등). 탈퇴 때 Apple 해지 여부를 정한다
    linked_providers: frozenset[str] = frozenset()


def canonical_uuid(value: str) -> UUID | None:
    """`value`가 소문자 하이픈 형식의 UUID 문자열이면 UUID, 아니면 None.

    이관 회원의 Firebase uid는 Supabase id 문자열 그대로다(#53). 일반 Firebase uid는 28자
    무작위 문자열이라 이 형식이 아니다.
    """
    try:
        parsed = UUID(value)
    except ValueError:
        return None
    return parsed if str(parsed) == value else None


async def find_or_create_user(session: AsyncSession, identity: TokenIdentity) -> User:
    """토큰의 회원을 찾고, 없으면 만든다. 같은 회원의 동시 첫 요청에도 행은 하나만 생긴다.

    - Supabase(전환기): `users.id = sub`. 없으면 그 id로 만든다(firebase_uid는 null)
    - Firebase: `firebase_uid = uid` → uid가 UUID면 `id = uid AND firebase_uid IS NULL`인 행에
      연결 → 없으면 새 행(uid가 UUID면 id = uid, 아니면 무작위 id)
    """
    if identity.kind == "supabase":
        user_id = canonical_uuid(identity.subject)
        if user_id is None:
            raise ValueError("supabase subject is not a uuid")
        return await _get_or_insert(
            session,
            select(User).where(User.id == user_id),
            lambda: User(id=user_id, auth_provider=identity.provider),
        )

    uid = identity.subject
    found = await session.scalar(select(User).where(User.firebase_uid == uid))
    if found is not None:
        return found
    uid_as_id = canonical_uuid(uid)
    if uid_as_id is not None:
        legacy = await session.scalar(
            select(User).where(User.id == uid_as_id, User.firebase_uid.is_(None))
        )
        if legacy is not None:
            legacy.firebase_uid = uid
            await session.flush()
            return legacy
    return await _get_or_insert(
        session,
        select(User).where(User.firebase_uid == uid),
        lambda: User(id=uid_as_id or uuid4(), firebase_uid=uid, auth_provider=identity.provider),
    )


async def _get_or_insert(session: AsyncSession, lookup: Any, make: Any) -> User:
    found = await session.scalar(lookup)
    if found is not None:
        return found
    try:
        async with session.begin_nested():
            user = make()
            session.add(user)
        return user
    except IntegrityError:
        # 같은 회원의 다른 요청이 먼저 만들었다. 그 행을 다시 읽는다
        found = await session.scalar(lookup)
        if found is None:
            raise
        return found
