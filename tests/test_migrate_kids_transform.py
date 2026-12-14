"""키즈 Supabase 이관의 순수 변환 시험(#52). DB 없이 돈다. 값은 모두 가짜."""

from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from jobs.migrate_kids.transform import MigrationError, SourceUser, plan_users

T1 = datetime(2025, 1, 1, tzinfo=UTC)
T2 = datetime(2025, 2, 1, tzinfo=UTC)


def src_user(**over) -> SourceUser:
    base = SourceUser(
        id=uuid4(),
        created_at=T1,
        providers=[("google", T1)],
        nickname="별",
        is_admin=False,
        role="user",
        favorite_libraries=[],
        is_active=True,
        unlinked_at=None,
        eula_agreed_at=None,
        has_profile=True,
    )
    return replace(base, **over)


def test_user_keeps_id_and_takes_first_identity_as_provider():
    u = src_user(providers=[("google", T2), ("email", T1)])
    plan = plan_users([u])
    assert plan.users == [
        {
            "id": u.id,
            "created_at": u.created_at,
            "firebase_uid": None,
            "nickname": "별",
            "auth_provider": "email",
            "is_admin": False,
            "favorite_libraries": [],
            "deleted_at": None,
        }
    ]


def test_withdrawn_users_are_left_out_and_listed():
    a, b = src_user(is_active=False), src_user(unlinked_at=T1)
    plan = plan_users([a, b])
    assert plan.users == []
    assert plan.withdrawn_ids == {a.id, b.id}


def test_nickname_over_20_is_cut_and_counted_and_blank_becomes_none():
    plan = plan_users([src_user(nickname="가" * 25), src_user(nickname="  ")])
    assert [r["nickname"] for r in plan.users] == ["가" * 20, None]
    assert plan.truncated_nicknames == 1


def test_user_without_profile_is_kept_with_empty_profile_fields():
    plan = plan_users([src_user(has_profile=False, nickname=None, is_admin=None, role=None)])
    assert plan.users[0]["nickname"] is None
    assert plan.users[0]["is_admin"] is False


def test_admin_role_or_flag_makes_admin():
    plan = plan_users([src_user(is_admin=True), src_user(role="admin", is_admin=False)])
    assert [r["is_admin"] for r in plan.users] == [True, True]


def test_eula_becomes_one_kids_legacy_terms_consent():
    plan = plan_users([src_user(eula_agreed_at=T1), src_user(eula_agreed_at=None)])
    assert plan.consents == [
        {
            "user_id": plan.users[0]["id"],
            "consent_type": "terms",
            "version": "kids-legacy",
            "app": "kids",
            "agreed_at": T1,
        }
    ]


def test_user_without_identity_stops_the_migration():
    with pytest.raises(MigrationError, match="로그인 제공자 없는 회원 1명"):
        plan_users([src_user(providers=[])])
