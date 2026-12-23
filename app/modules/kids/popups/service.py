"""앱 첫 화면 팝업(`kids.popups`, 0013). 옛 앱처럼 사용 중인 팝업 중 가장 최근 것 하나를 준다.

만료 시각이 지난 팝업은 사용 중이어도 주지 않는다. 팝업 관리는 관리자 API(#50)가 한다.
"""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import or_, select

from app.modules.kids import store
from app.modules.kids.kst import as_utc
from app.modules.kids.models import Popup

from .schemas import CurrentPopupResponse, PopupItem


async def current(user_id: UUID) -> CurrentPopupResponse:
    now = datetime.now(UTC)
    stmt = (
        select(Popup)
        .where(Popup.is_active.is_(True), or_(Popup.expires_at.is_(None), Popup.expires_at > now))
        .order_by(Popup.created_at.desc(), Popup.id.desc())
        .limit(1)
    )
    async with store.transaction(user_id) as session:
        row = (await session.execute(stmt)).scalar_one_or_none()
    if row is None:
        return CurrentPopupResponse(popup=None)
    return CurrentPopupResponse(
        popup=PopupItem(
            id=row.id,
            title=row.title,
            content=row.content,
            image_url=row.image_url,
            link_url=row.link_url,
            expires_at=as_utc(row.expires_at) if row.expires_at else None,
            created_at=as_utc(row.created_at),
        )
    )
