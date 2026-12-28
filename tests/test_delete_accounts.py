"""탈퇴 삭제 작업(jobs/delete_accounts.py). 메모리 SQLite와 가짜 외부 삭제를 쓴다.

연관 데이터의 연쇄 삭제와 DB 역할은 실제 Postgres로 확인한다
(tests/postgres/test_account_deletion.py).
"""

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core import db
from app.core.errors import UpstreamUnavailable
from app.core.users import AccountDeletionTask, User, deletion_targets
from app.integrations.firebase import accounts as firebase_accounts
from app.integrations.supabase import admin as supabase_admin
from app.main import app
from jobs import delete_accounts as job
from tests.auth_tokens import firebase_token, supabase_token

NOW = datetime(2026, 12, 20, 4, 0, tzinfo=UTC)
client = TestClient(app)


def run(coro):
    return asyncio.run(coro)


def add_user(maker, *, firebase_uid: str | None, deleted_days_ago: float | None, id=None) -> UUID:
    user_id = id or uuid4()

    async def insert():
        async with maker() as session, session.begin():
            session.add(
                User(
                    id=user_id,
                    firebase_uid=firebase_uid,
                    auth_provider="google",
                    deleted_at=None
                    if deleted_days_ago is None
                    else NOW - timedelta(days=deleted_days_ago),
                )
            )

    run(insert())
    return user_id


def user_ids(maker) -> set[UUID]:
    async def read():
        async with maker() as session:
            return set(await session.scalars(select(User.id)))

    return run(read())


def tasks(maker) -> dict[tuple[str, str], AccountDeletionTask]:
    async def read():
        async with maker() as session:
            rows = await session.scalars(select(AccountDeletionTask))
            return {(t.target, t.subject): t for t in rows}

    return run(read())


@pytest.fixture
def external(monkeypatch) -> dict[str, list[str]]:
    """외부 삭제를 기록만 한다. failing에 넣은 계정은 실패한다."""
    calls: dict[str, list[str]] = {"firebase": [], "supabase": [], "failing": []}

    async def fb(uid: str) -> None:
        calls["firebase"].append(uid)
        if uid in calls["failing"]:
            raise UpstreamUnavailable("firebase", "delete 500")

    async def sb(user_id: UUID) -> None:
        calls["supabase"].append(str(user_id))
        if str(user_id) in calls["failing"]:
            raise UpstreamUnavailable("supabase", "admin delete 500")

    monkeypatch.setattr(firebase_accounts, "delete_account", fb)
    monkeypatch.setattr(supabase_admin, "delete_auth_user", sb)
    return calls


class TestDeletionTargets:
    def test_new_firebase_member_has_firebase_only(self):
        uid = "AbCdEfGh1234567890abcdefGHIJ"
        assert deletion_targets(uuid4(), uid) == [("firebase", uid)]

    def test_migrated_member_also_has_supabase(self):
        user_id = uuid4()
        assert deletion_targets(user_id, str(user_id)) == [
            ("firebase", str(user_id)),
            ("supabase", str(user_id)),
        ]

    def test_member_not_yet_on_firebase_also_deletes_imported_firebase_account(self):
        # #53으로 uid = id인 Firebase 계정을 미리 만들어 두었을 수 있다
        user_id = uuid4()
        assert deletion_targets(user_id, None) == [
            ("firebase", str(user_id)),
            ("supabase", str(user_id)),
        ]

    def test_member_created_by_web_kakao_login_is_not_supabase(self):
        # 서버가 만든 카카오 회원의 uid는 uuid5다(#119). Supabase id(uuid4)와 달리 계정이 없다
        user_id = uuid5(NAMESPACE_URL, "kakao-test")
        assert deletion_targets(user_id, str(user_id)) == [("firebase", str(user_id))]

    def test_uuid_uid_of_another_member_is_not_supabase(self):
        assert [t for t, _ in deletion_targets(uuid4(), str(uuid4()))] == ["firebase"]


def test_deletes_only_members_past_grace(memory_db, external):
    expired = add_user(memory_db, firebase_uid="uidOld", deleted_days_ago=7.01)
    in_grace = add_user(memory_db, firebase_uid="uidRecent", deleted_days_ago=6.9)
    exactly = add_user(memory_db, firebase_uid="uidExact", deleted_days_ago=7)
    active = add_user(memory_db, firebase_uid="uidActive", deleted_days_ago=None)

    result = run(job.delete_expired_members(NOW))

    assert result == (1, 0)
    assert user_ids(memory_db) == {in_grace, exactly, active}
    assert expired not in user_ids(memory_db)
    assert set(tasks(memory_db)) == {("firebase", "uidOld")}


def test_full_run_deletes_external_accounts_and_clears_tasks(memory_db, external, monkeypatch):
    monkeypatch.setattr(db, "get_engine", lambda: _SpyEngine())
    migrated = uuid4()
    add_user(memory_db, firebase_uid=str(migrated), deleted_days_ago=8, id=migrated)
    add_user(memory_db, firebase_uid="uidNew", deleted_days_ago=30)

    result = run(job.run(NOW))

    assert result == job.DeletionResult(
        members=2, member_failures=0, external=3, external_failures=0
    )
    assert result.ok
    assert sorted(external["firebase"]) == sorted([str(migrated), "uidNew"])
    assert external["supabase"] == [str(migrated)]
    assert user_ids(memory_db) == set()
    # 끝낸 삭제도 하루 동안은 남아 이미 발급된 토큰을 막는다
    assert len(tasks(memory_db)) == 3
    assert all(t.completed_at is not None for t in tasks(memory_db).values())

    # 하루가 지나면 정리하고, 끝낸 삭제를 다시 부르지 않는다
    later = run(job.run(NOW + timedelta(days=1, minutes=1)))
    assert later == job.DeletionResult(
        members=0, member_failures=0, external=0, external_failures=0
    )
    assert tasks(memory_db) == {}
    assert len(external["firebase"]) == 2


def test_failed_external_delete_stays_for_retry(memory_db, external, monkeypatch, caplog):
    monkeypatch.setattr(db, "get_engine", lambda: _SpyEngine())
    add_user(memory_db, firebase_uid="uidFail", deleted_days_ago=8)
    add_user(memory_db, firebase_uid="uidOk", deleted_days_ago=8)
    external["failing"].append("uidFail")

    with caplog.at_level(logging.INFO, logger="jobs.delete_accounts"):
        first = run(job.run(NOW))

    assert first == job.DeletionResult(
        members=2, member_failures=0, external=1, external_failures=1
    )
    assert not first.ok
    left = tasks(memory_db)
    assert {k for k, t in left.items() if t.completed_at is None} == {("firebase", "uidFail")}
    assert left["firebase", "uidOk"].completed_at is not None
    assert left["firebase", "uidFail"].attempts == 1
    assert left["firebase", "uidFail"].last_error == "firebase: delete 500"
    # 로그에는 건수와 오류 종류만 남는다
    assert "uidFail" not in caplog.text
    assert "uidOk" not in caplog.text
    assert "external_failures=1" in caplog.text

    # 다음 날 다시 시도해 성공하면 완료로 바뀌고, 그 하루 뒤 목록에서 빠진다
    external["failing"].clear()
    second = run(job.run(NOW + timedelta(days=1)))
    assert second == job.DeletionResult(
        members=0, member_failures=0, external=1, external_failures=0
    )
    assert all(t.completed_at is not None for t in tasks(memory_db).values())
    run(job.run(NOW + timedelta(days=2, minutes=1)))
    assert tasks(memory_db) == {}


def test_member_restored_after_listing_is_kept(memory_db, external, monkeypatch):
    user_id = add_user(memory_db, firebase_uid="uidRestore", deleted_days_ago=8)
    real = job._delete_member

    async def restore_first(uid, cutoff):
        async with memory_db() as session, session.begin():
            (await session.get_one(User, uid)).deleted_at = None
        return await real(uid, cutoff)

    monkeypatch.setattr(job, "_delete_member", restore_first)
    assert run(job.delete_expired_members(NOW)) == (0, 0)
    assert user_id in user_ids(memory_db)
    assert tasks(memory_db) == {}


def test_one_member_failure_does_not_stop_others(memory_db, external, monkeypatch, caplog):
    bad = add_user(memory_db, firebase_uid="uidBad", deleted_days_ago=9)
    add_user(memory_db, firebase_uid="uidGood", deleted_days_ago=8)
    real = job._delete_member

    async def flaky(uid, cutoff):
        if uid == bad:
            raise RuntimeError("boom")
        return await real(uid, cutoff)

    monkeypatch.setattr(job, "_delete_member", flaky)
    with caplog.at_level(logging.ERROR, logger="jobs.delete_accounts"):
        assert run(job.delete_expired_members(NOW)) == (1, 1)
    assert user_ids(memory_db) == {bad}
    assert str(bad) not in caplog.text


@pytest.mark.usefixtures("auth_settings")
class TestPendingDeletionBlocksLogin:
    """회원 행은 지웠지만 외부 계정 삭제가 남은 동안, 그 토큰으로 회원을 새로 만들지 않는다."""

    def _pending(self, maker, target: str, subject: str) -> None:
        async def insert():
            async with maker() as session, session.begin():
                session.add(AccountDeletionTask(target=target, subject=subject))

        run(insert())

    def test_firebase(self, memory_db):
        self._pending(memory_db, "firebase", "uidGone")
        resp = client.get(
            "/api/v1/me", headers={"Authorization": f"Bearer {firebase_token('uidGone')}"}
        )
        assert resp.status_code == 403
        assert resp.json() == {"error": "account_deleted"}
        assert user_ids(memory_db) == set()

    def test_supabase(self, memory_db):
        sub = str(uuid4())
        self._pending(memory_db, "supabase", sub)
        resp = client.get("/api/v1/me", headers={"Authorization": f"Bearer {supabase_token(sub)}"})
        assert resp.status_code == 403
        assert user_ids(memory_db) == set()

    def test_old_token_right_after_external_delete(self, memory_db, external, monkeypatch):
        """외부 계정을 지운 직후에도 그 전에 받은 토큰(최대 1시간 유효)으로 회원이 생기지 않는다."""
        monkeypatch.setattr(db, "get_engine", lambda: _SpyEngine())
        token = firebase_token("uidJustDeleted")
        assert (
            client.get("/api/v1/me", headers={"Authorization": f"Bearer {token}"}).status_code
            == 200
        )

        async def mark_deleted():
            async with memory_db() as session, session.begin():
                user = await session.scalar(
                    select(User).where(User.firebase_uid == "uidJustDeleted")
                )
                assert user is not None
                user.deleted_at = NOW - timedelta(days=8)

        run(mark_deleted())
        result = run(job.run(NOW))
        assert result.members == 1
        assert result.external == 1
        assert external["firebase"] == ["uidJustDeleted"]

        resp = client.get("/api/v1/me", headers={"Authorization": f"Bearer {token}"})
        assert resp.status_code == 403
        assert user_ids(memory_db) == set()

    def test_restore_is_blocked_too(self, memory_db):
        self._pending(memory_db, "firebase", "uidGone2")
        resp = client.post(
            "/api/v1/me/restore",
            headers={"Authorization": f"Bearer {firebase_token('uidGone2')}"},
        )
        assert resp.status_code == 403


def test_main_exits_nonzero_on_failure(monkeypatch):
    async def failing_run():
        return job.DeletionResult(members=0, member_failures=0, external=0, external_failures=1)

    monkeypatch.setattr(job, "run", failing_run)
    with pytest.raises(SystemExit) as exit_info:
        job.main()
    assert exit_info.value.code == 1


def test_main_exits_zero_on_success(monkeypatch):
    async def ok_run():
        return job.DeletionResult(members=1, member_failures=0, external=1, external_failures=0)

    monkeypatch.setattr(job, "run", ok_run)
    job.main()  # SystemExit 없음


class _SpyEngine:
    disposed = False

    async def dispose(self) -> None:
        self.disposed = True
