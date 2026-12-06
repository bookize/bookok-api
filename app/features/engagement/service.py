"""피드백·클릭 저장 규칙: 있는 추천·책에만 받고, 피드백은 책당 1회."""

from sqlalchemy.exc import IntegrityError

from app.core import db

from . import repository
from .schemas import ClickRequest, FeedbackRequest


class NotFound(Exception):
    """그 추천이 없거나, 그 추천에 그 책이 없었다."""


class AlreadySubmitted(Exception):
    """같은 책에 이미 피드백을 보냈다."""


async def submit_feedback(req: FeedbackRequest) -> None:
    try:
        async with db.transaction() as session:
            if not await repository.item_exists(session, req.request_id, req.isbn):
                raise NotFound
            await repository.add_feedback(session, req.request_id, req.isbn, req.vote)
    except IntegrityError as exc:
        # 존재는 위에서 확인했으니 남는 위반은 중복이다(동시에 두 번 보낸 경우 포함).
        raise AlreadySubmitted from exc


async def record_click(req: ClickRequest) -> None:
    async with db.transaction() as session:
        if not await repository.item_exists(session, req.request_id, req.isbn):
            raise NotFound
        await repository.add_click(session, req.request_id, req.isbn, req.target)
