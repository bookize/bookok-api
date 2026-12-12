"""탈퇴 유예가 끝난 회원 삭제 작업 (docs/09-shared-backend.md 6장, docs/08-shared-db.md 2장).

1. 탈퇴를 요청한 지 7일이 지난 회원을 **한 명씩 따로 트랜잭션으로** 지운다. 같은 트랜잭션에서
   회원 행을 지우고(연관 데이터는 외래 키 연쇄 삭제) 남은 외부 계정 삭제를 할 일 목록
   (`account_deletion_tasks`)에 넣는다. 한 회원이 실패해도 다른 회원은 계속 지운다.
2. 할 일 목록 전체(전날 실패한 것 포함)를 처리한다. Firebase 계정과, 이관 회원이면 Supabase
   계정을 지운다. 성공하면 완료 시각을 남기고, 실패하면 시도 횟수와 오류 종류를 남겨 다음
   실행에서 다시 시도한다. 작업이 중간에 멈춰도 목록이 남아 외부 계정 삭제가 빠지지 않는다.
3. 완료한 지 하루가 지난 행을 지운다. 그전까지는 이미 발급된 토큰(최대 1시간 유효)이 회원을
   새로 만들지 못하게 인증 의존성이 이 행을 보고 403으로 막는다.

하나라도 실패하면 종료 코드 1로 끝나 Cloud Run 작업 실패로 알린다. 로그에는 건수와 오류 종류만
남기고 회원 id·uid는 남기지 않는다. DB 역할은 삭제 전용 `api_purge`(`DB_ROLE_SWITCH`가 켜졌을 때).
여러 번 실행해도 결과가 같다.

매일 한 번 실행한다(스케줄러는 배포 환경이 정한다). DATABASE_URL이 필요하다.
    uv run python -m jobs.delete_accounts
"""

import asyncio
import logging
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import cast
from uuid import UUID

from sqlalchemy import CursorResult, delete, select

from app.core import db
from app.core.errors import UpstreamUnavailable
from app.core.users import (
    DELETION_GRACE,
    DELETION_TASK_KEEP,
    AccountDeletionTask,
    User,
    deletion_targets,
)
from app.integrations.firebase import accounts as firebase_accounts
from app.integrations.supabase import admin as supabase_admin

ROLE: db.DbRole = "api_purge"

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class DeletionResult:
    members: int  # 지운 회원 수
    member_failures: int  # 지우지 못한 회원 수(다음 실행에서 다시 시도)
    external: int  # 끝낸 외부 계정 삭제 수
    external_failures: int  # 이번에 실패해 목록에 남은 외부 계정 삭제 수

    @property
    def ok(self) -> bool:
        return self.member_failures == 0 and self.external_failures == 0


async def delete_expired_members(now: datetime) -> tuple[int, int]:
    """유예가 끝난 회원을 지우고 (지운 수, 실패 수)를 돌려준다.

    정확히 7일째인 회원은 아직 남긴다(`deleted_at < now - 7일`인 회원만 지운다).
    """
    cutoff = now - DELETION_GRACE
    async with db.transaction(ROLE) as session:
        ids = list(
            await session.scalars(
                select(User.id).where(User.deleted_at < cutoff).order_by(User.deleted_at)
            )
        )
    deleted = failed = 0
    for user_id in ids:
        try:
            if await _delete_member(user_id, cutoff):
                deleted += 1
        except Exception as exc:  # 한 회원의 실패가 다른 회원의 삭제를 막지 않는다
            failed += 1
            log.error("account deletion: member delete failed error=%s", type(exc).__name__)
    return deleted, failed


async def _delete_member(user_id: UUID, cutoff: datetime) -> bool:
    async with db.transaction(ROLE) as session:
        # 목록을 읽은 뒤 복구했을 수 있어 조건을 다시 건다. 한 문장이라 복구와 겹쳐도 DB가 행을
        # 잠가 둘 중 하나만 이긴다(FOR UPDATE는 UPDATE 권한이 필요해 쓰지 않는다)
        deleted = await session.execute(
            delete(User)
            .where(User.id == user_id, User.deleted_at < cutoff)
            .returning(User.firebase_uid)
        )
        row = deleted.one_or_none()
        if row is None:
            return False
        for target, subject in deletion_targets(user_id, row.firebase_uid):
            task = await session.get(AccountDeletionTask, (target, subject))
            if task is None:
                session.add(AccountDeletionTask(target=target, subject=subject))
            else:
                task.completed_at = None  # 같은 계정이 다시 생겨 다시 지워야 한다
    return True


async def _delete_external(target: str, subject: str) -> None:
    if target == "firebase":
        await firebase_accounts.delete_account(subject)
    elif target == "supabase":
        await supabase_admin.delete_auth_user(UUID(subject))
    else:
        raise ValueError("unknown deletion target")


def _error_kind(exc: Exception) -> str:
    """오류 종류만. UpstreamUnavailable의 메시지는 우리가 만든 "출처: 단계 상태코드"다."""
    if isinstance(exc, UpstreamUnavailable):
        return str(exc)[:200]
    return type(exc).__name__


async def process_tasks(now: datetime) -> tuple[int, int]:
    """외부 계정 삭제 목록을 처리하고 (끝낸 수, 실패 수)를 돌려준다."""
    async with db.transaction(ROLE) as session:
        rows = await session.execute(
            select(AccountDeletionTask.target, AccountDeletionTask.subject)
            .where(AccountDeletionTask.completed_at.is_(None))
            .order_by(AccountDeletionTask.created_at)
        )
        keys = [(target, subject) for target, subject in rows]
    done = failed = 0
    for target, subject in keys:
        error: str | None = None
        try:
            await _delete_external(target, subject)
        except Exception as exc:  # 한 계정의 실패가 다른 계정의 삭제를 막지 않는다
            error = _error_kind(exc)
        async with db.transaction(ROLE) as session:
            task = await session.get(AccountDeletionTask, (target, subject))
            if task is None:
                continue
            task.last_attempt_at = now
            if error is None:
                task.completed_at = now  # 토큰이 만료될 때까지 남겨 둔다(clear_completed_tasks)
                done += 1
                continue
            task.attempts += 1
            task.last_error = error
            failed += 1
            log.error(
                "account deletion: %s delete failed attempts=%d error=%s",
                target,
                task.attempts,
                error,
            )
    return done, failed


async def clear_completed_tasks(now: datetime) -> int:
    """완료한 지 `DELETION_TASK_KEEP`이 지난 행을 지우고 지운 수를 돌려준다."""
    async with db.transaction(ROLE) as session:
        result = await session.execute(
            delete(AccountDeletionTask).where(
                AccountDeletionTask.completed_at < now - DELETION_TASK_KEEP
            )
        )
    return cast(CursorResult, result).rowcount


async def run(now: datetime | None = None) -> DeletionResult:
    engine = db.get_engine()  # DATABASE_URL이 없으면 여기서 바로 실패한다
    now = now or datetime.now(UTC)
    try:
        members, member_failures = await delete_expired_members(now)
        external, external_failures = await process_tasks(now)
        await clear_completed_tasks(now)
    finally:
        await engine.dispose()
    result = DeletionResult(members, member_failures, external, external_failures)
    log.log(
        logging.INFO if result.ok else logging.ERROR,
        "account deletion done members=%d member_failures=%d external=%d external_failures=%d",
        result.members,
        result.member_failures,
        result.external,
        result.external_failures,
    )
    return result


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    result = asyncio.run(run())
    if not result.ok:
        sys.exit(1)


if __name__ == "__main__":
    main()
