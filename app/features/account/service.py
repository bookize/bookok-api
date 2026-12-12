"""계정 공통: 내 정보, 약관 동의. 회원은 인증 의존성이 이미 찾았거나 만들었다."""

from uuid import UUID

from sqlalchemy import select

from app.core import db
from app.core.users import User

from .models import UserConsent
from .schemas import ConsentRequest, ConsentResponse, MeResponse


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
