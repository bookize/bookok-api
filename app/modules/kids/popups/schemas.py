"""앱 첫 화면 팝업 스키마(/api/v1/kids/popups/current)."""

from datetime import datetime
from uuid import UUID

from app.core.schema import CamelModel


class PopupItem(CamelModel):
    id: UUID
    title: str
    content: str | None
    image_url: str | None
    link_url: str | None
    """누르면 열 주소. 없으면 null"""
    expires_at: datetime | None
    created_at: datetime


class CurrentPopupResponse(CamelModel):
    """보여 줄 팝업이 없으면 `popup`이 null이다. "하루 동안 보지 않기"는 앱이 기기에 저장한다."""

    popup: PopupItem | None
