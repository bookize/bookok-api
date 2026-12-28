"""계정 공통: 내 정보, 약관 동의, 탈퇴·복구. 회원은 인증 의존성이 이미 찾았거나 만들었다."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import select

from app.core import db
from app.core.auth import AuthUser
from app.core.config import settings
from app.core.errors import (
    FirebaseLoginRequired,
    InvalidField,
    ReauthRequired,
    UpstreamUnavailable,
)
from app.core.users import DELETION_GRACE, User
from app.integrations.apple import client as apple

from .models import UserConsent
from .schemas import (
    ConsentRequest,
    ConsentResponse,
    DeleteMeRequest,
    DeletionResponse,
    MeResponse,
)

REAUTH_WINDOW = timedelta(minutes=5)  # 탈퇴는 이 안에 다시 로그인한 토큰만 받는다


def _me(user: User) -> MeResponse:
    return MeResponse(
        id=user.id,
        nickname=user.nickname,
        auth_provider=user.auth_provider,
        created_at=user.created_at,
    )


def _consent(row: UserConsent) -> ConsentResponse:
    return ConsentResponse.model_validate(
        {
            "consent_type": row.consent_type,
            "version": row.version,
            "app": row.app,
            "agreed_at": row.agreed_at,
            "withdrawn_at": row.withdrawn_at,
        }
    )


async def get_me(user_id: UUID) -> MeResponse:
    async with db.transaction(user_id=user_id) as session:
        user = await session.get_one(User, user_id)
        return _me(user)


async def update_nickname(user_id: UUID, nickname: str) -> MeResponse:
    async with db.transaction(user_id=user_id) as session:
        user = await session.get_one(User, user_id)
        user.nickname = nickname
        await session.flush()
        return _me(user)


async def list_consents(user_id: UUID) -> list[ConsentResponse]:
    """동의 이력 전체(오래된 것부터). 버전이 바뀌어 다시 동의하면 행이 하나 더 생긴다."""
    async with db.transaction(user_id=user_id) as session:
        rows = await session.scalars(
            select(UserConsent)
            .where(UserConsent.user_id == user_id)
            .order_by(UserConsent.agreed_at, UserConsent.id)
        )
        return [_consent(r) for r in rows]


async def add_consent(user_id: UUID, req: ConsentRequest) -> ConsentResponse:
    async with db.transaction(user_id=user_id) as session:
        row = UserConsent(
            user_id=user_id, consent_type=req.consent_type, version=req.version, app=req.app
        )
        session.add(row)
        await session.flush()
        await session.refresh(row)  # agreed_at(서버 기본값)을 읽는다
        return _consent(row)


async def request_deletion(
    user: AuthUser, req: DeleteMeRequest, now: datetime | None = None
) -> DeletionResponse:
    """탈퇴를 요청한다(docs/09-shared-backend.md 6장). 회원 데이터는 유예 뒤 삭제 작업이 지운다.

    순서: Firebase 토큰 확인 → 재인증 확인 → (Apple 회원) 토큰 해지 → `deleted_at` 기록.
    Apple 해지가 실패하면 탈퇴를 기록하지 않는다(해지 없이 탈퇴되는 일을 막는다).
    """
    token = user.token
    if token.kind != "firebase":
        raise FirebaseLoginRequired
    now = now or datetime.now(UTC)
    if token.auth_time is None or now - token.auth_time > REAUTH_WINDOW:
        raise ReauthRequired
    if token.provider == "apple" or "apple" in token.linked_providers:
        await _revoke_apple(req)

    async with db.transaction(user_id=user.id) as session:
        row = await session.get_one(User, user.id)
        row.deleted_at = now
        await session.flush()
    return DeletionResponse(deleted_at=now, purge_after=now + DELETION_GRACE)


async def _revoke_apple(req: DeleteMeRequest) -> None:
    if req.apple_authorization_code is None:
        raise InvalidField("appleAuthorizationCode")
    if req.app is None:
        raise InvalidField("app")
    client_id = settings.apple_client_ids.get(req.app)
    if client_id is None:
        raise UpstreamUnavailable("apple", "not configured")
    redirect_uri = settings.apple_redirect_uri if req.app == "web" else None
    try:
        await apple.revoke_with_code(req.apple_authorization_code, client_id, redirect_uri)
    except apple.AppleCodeRejected as exc:
        raise InvalidField("appleAuthorizationCode") from exc


async def restore(user_id: UUID) -> MeResponse:
    """탈퇴 유예 중이면 탈퇴를 취소한다. 탈퇴하지 않은 회원에게는 아무 일도 하지 않는다."""
    async with db.transaction(user_id=user_id) as session:
        user = await session.get_one(User, user_id)
        user.deleted_at = None
        await session.flush()
        return _me(user)
