"""키즈 자녀 조회·추가·수정·삭제.

`KIDS_CLOUDSQL_ENABLED`가 켜져 있으면 Cloud SQL(`kids.children`)만 쓴다. 꺼져 있으면 조회와
이름·별명 수정만 전환기 Supabase로 하고(supabase.py, `KIDS_SUPABASE_ENABLED`), 나머지는 503이다.
설정 하나로 키즈 API 전체가 한 저장소만 보게 해 자녀 추가와 조회가 어긋나지 않게 한다(#50).
"""

from uuid import UUID

from app.core.errors import UpstreamUnavailable
from app.modules.kids import store
from app.modules.kids.models import AGE_GROUPS
from app.modules.kids.supabase import kids_transaction

from . import cloudsql_repository, repository
from .schemas import (
    MAX_CHILDREN,
    ChildResponse,
    CreateChildRequest,
    UpdateChildRequest,
    age_group_for,
)

# Supabase로도 고칠 수 있는 필드(#48 범위). 나머지는 Cloud SQL 전환 뒤에만
_SUPABASE_EDITABLE = frozenset({"name", "nickname"})


class NotFound(Exception):
    """자녀가 없거나 내 자녀가 아니다(존재 여부를 알리지 않으려고 둘을 구분하지 않는다)."""


class ChildLimitReached(Exception):
    """자녀를 더 추가할 수 없다(MAX_CHILDREN). 409 child_limit_reached."""


def _response(row: dict) -> ChildResponse:
    stored = row.get("age_group")
    age_group = stored if stored in AGE_GROUPS else age_group_for(row.get("birthdate"))
    return ChildResponse.model_validate({**row, "age_group": age_group})


async def list_children(user_id: UUID) -> list[ChildResponse]:
    if store.enabled():
        async with store.transaction(user_id) as session:
            rows = await cloudsql_repository.list_children(session, user_id)
    else:
        async with kids_transaction(user_id) as session:
            rows = await repository.list_children(session, user_id)
    return [_response(r) for r in rows]


async def create_child(user_id: UUID, req: CreateChildRequest) -> ChildResponse:
    # 부모가 고른 연령 구분만 저장한다. 고르지 않았으면 비워 두고 응답 때마다 생년월일로 계산한다
    # (계산값을 저장하면 해가 바뀌어도 그대로 남는다)
    values = req.model_dump(exclude={"guardian_consent_version"})
    async with store.transaction(user_id) as session:
        # 동시에 추가해도 한도를 넘지 않게 부모마다 줄 세운다
        await store.lock(session, f"kids.children:{user_id}")
        if await cloudsql_repository.count_children(session, user_id) >= MAX_CHILDREN:
            raise ChildLimitReached
        row = await cloudsql_repository.add_child(
            session, user_id, values, req.guardian_consent_version
        )
    return _response(row)


async def update_child(user_id: UUID, child_id: int, req: UpdateChildRequest) -> ChildResponse:
    values = req.changes()
    if "birthdate" in values and "age_group" not in values:
        # 생년월일만 고치면 예전 연령 구분을 비워 새 생년월일로 계산되게 한다
        values["age_group"] = None
    if store.enabled():
        async with store.transaction(user_id) as session:
            row = await cloudsql_repository.update_child(session, user_id, child_id, values)
    else:
        if not values.keys() <= _SUPABASE_EDITABLE:
            raise UpstreamUnavailable("kids_store", "disabled")
        async with kids_transaction(user_id) as session:
            row = await repository.update_child(session, user_id, child_id, values)
    if row is None:
        raise NotFound
    return _response(row)


async def delete_child(user_id: UUID, child_id: int) -> None:
    async with store.transaction(user_id) as session:
        deleted = await cloudsql_repository.delete_child(session, user_id, child_id)
    if not deleted:
        raise NotFound
