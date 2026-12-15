"""키즈 자녀 조회·수정. 전환기에는 Supabase에서 읽고 쓴다(supabase.py)."""

from uuid import UUID

from app.modules.kids.supabase import kids_transaction

from . import repository
from .schemas import ChildResponse, UpdateChildRequest


class NotFound(Exception):
    """자녀가 없거나 내 자녀가 아니다(존재 여부를 알리지 않으려고 둘을 구분하지 않는다)."""


async def list_children(user_id: UUID) -> list[ChildResponse]:
    async with kids_transaction(user_id) as session:
        rows = await repository.list_children(session, user_id)
    return [ChildResponse.model_validate(r) for r in rows]


async def update_child(user_id: UUID, child_id: int, req: UpdateChildRequest) -> ChildResponse:
    values = req.model_dump(exclude_none=True)
    async with kids_transaction(user_id) as session:
        row = await repository.update_child(session, user_id, child_id, values)
    if row is None:
        raise NotFound
    return ChildResponse.model_validate(row)
