"""키즈 회원 Firebase 가져오기(#53). 변환 규칙과 Identity Toolkit 호출. 값은 모두 가짜."""

import asyncio
import base64
import json
from dataclasses import replace
from datetime import UTC, datetime
from uuid import UUID, uuid4

import httpx
import pytest

from app.core.config import settings
from jobs.import_kids_firebase import run
from jobs.import_kids_firebase.transform import (
    ImportAbort,
    SourceAccount,
    SourceIdentity,
    plan_import,
    to_record,
)

T1 = datetime(2025, 1, 1, tzinfo=UTC)
T2 = datetime(2025, 2, 1, tzinfo=UTC)
HASH = "$2a$10$abcdefghijklmnopqrstuuABCDEFGHIJKLMNOPQRSTUVWXYZ01234"


def account(**over) -> SourceAccount:
    base = SourceAccount(
        id=uuid4(),
        email="kid@example.com",
        email_confirmed=True,
        password_hash="",
        created_at=T1,
        last_sign_in_at=T2,
        banned=False,
        auth_deleted=False,
        withdrawn=False,
        identities=[SourceIdentity("google", "g-sub-1", "kid@example.com")],
    )
    return replace(base, **over)


# ── 변환 ─────────────────────────────────────────────────────────────────────


def test_google_member_keeps_supabase_id_as_uid():
    a = account()
    assert to_record(a) == {
        "localId": str(a.id),
        "createdAt": str(int(T1.timestamp() * 1000)),
        "lastLoginAt": str(int(T2.timestamp() * 1000)),
        "email": "kid@example.com",
        "emailVerified": True,
        "providerUserInfo": [
            {"providerId": "google.com", "rawId": "g-sub-1", "email": "kid@example.com"}
        ],
    }


def test_email_member_imports_bcrypt_hash_as_is():
    a = account(
        email="Mom@Example.com",
        password_hash=HASH,
        identities=[SourceIdentity("email", "x", "mom@example.com")],
    )
    record = to_record(a)
    assert base64.b64decode(record["passwordHash"]).decode() == HASH
    assert record["email"] == "mom@example.com"
    assert "providerUserInfo" not in record


def test_email_and_google_member_gets_both():
    a = account(
        password_hash=HASH,
        identities=[
            SourceIdentity("email", "x", "kid@example.com"),
            SourceIdentity("google", "g-sub-1", "kid@example.com"),
        ],
    )
    plan = plan_import([a])
    assert plan.providers == {"google.com": 1, "password": 1}


def test_apple_and_kakao_links():
    apple = account(
        email="a@privaterelay.appleid.com", identities=[SourceIdentity("apple", "a.1", None)]
    )
    kakao = account(email=None, identities=[SourceIdentity("kakao", "1234567", None)])
    plan = plan_import([apple, kakao])
    assert plan.providers == {"apple.com": 1, "oidc.kakao": 1}
    kakao_record = plan.records[1]
    assert kakao_record["providerUserInfo"] == [{"providerId": "oidc.kakao", "rawId": "1234567"}]
    assert "email" not in kakao_record


def test_banned_member_is_disabled():
    assert to_record(account(banned=True))["disabled"] is True


def test_withdrawn_and_deleted_members_are_skipped():
    gone = account(withdrawn=True)
    soft_deleted = account(auth_deleted=True)
    requested = account()
    kept = account(email="k@example.com", identities=[SourceIdentity("google", "g2", None)])
    plan = plan_import([gone, soft_deleted, requested, kept], frozenset({requested.id}))
    assert [r["localId"] for r in plan.records] == [str(kept.id)]
    assert plan.skipped == {"withdrawn": 1, "supabase_deleted": 1, "deletion_requested": 1}


@pytest.mark.parametrize(
    ("over", "message"),
    [
        ({"identities": []}, "로그인 제공자 없는"),
        ({"identities": [SourceIdentity("github", "1", None)]}, "지원하지 않는"),
        ({"identities": [SourceIdentity("google", "", None)]}, "고유 ID가 없는"),
        ({"password_hash": "$argon2id$v=19$x"}, "bcrypt가 아닌"),
        ({"email": None, "password_hash": HASH}, "이메일 없이"),
        ({"identities": [SourceIdentity("email", "x", None)]}, "로그인할 방법이 없는"),
    ],
    ids=["no-provider", "unknown-provider", "no-raw-id", "not-bcrypt", "hash-no-email", "no-way"],
)
def test_stops_on_unusable_source(over, message):
    with pytest.raises(ImportAbort, match=message):
        plan_import([account(**over)])


def test_stops_on_duplicate_email_or_provider_link():
    with pytest.raises(ImportAbort, match="이메일이 겹치는"):
        plan_import([account(), account(identities=[SourceIdentity("google", "g2", None)])])
    with pytest.raises(ImportAbort, match="공급자 ID가 겹치는"):
        plan_import([account(), account(email="b@example.com")])


def test_errors_do_not_contain_member_values():
    with pytest.raises(ImportAbort) as err:
        plan_import([account(), account(identities=[SourceIdentity("google", "g2", None)])])
    assert "@" not in str(err.value)


def test_error_kind_hides_identifiers():
    uid = str(uuid4())
    msg = f"Email kid@example.com already exists for {uid} raw 1234567"
    assert run.error_kind(msg) == "Email * already exists for * raw *"


# ── Firebase 호출 ────────────────────────────────────────────────────────────


class FakeToolkit:
    """accounts:lookup·batchCreate만 흉내 낸다. 받은 요청을 모은다."""

    def __init__(self, existing: set[str] | None = None, reject: set[str] | None = None):
        self.users: dict[str, dict] = {uid: {"localId": uid} for uid in existing or set()}
        self.reject = reject or set()
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        body = json.loads(request.content)
        if request.url.path.endswith("accounts:lookup"):
            users = [self.users[u] for u in body["localId"] if u in self.users]
            return httpx.Response(200, json={"users": users} if users else {})
        if request.url.path.endswith("accounts:batchCreate"):
            errors = []
            for index, user in enumerate(body["users"]):
                if user["localId"] in self.reject:
                    errors.append({"index": index, "message": f"bad {user['localId']}"})
                else:
                    self.users[user["localId"]] = user
            return httpx.Response(200, json={"error": errors} if errors else {})
        return httpx.Response(404)


@pytest.fixture
def toolkit(monkeypatch):
    def use(fake: FakeToolkit) -> FakeToolkit:
        monkeypatch.setattr(run, "_transport", httpx.MockTransport(fake))
        return fake

    monkeypatch.setenv(run.TOKEN_ENV, "user-token")
    return use


TENANT = run.Target(project="test-project", tenant="rehearsal-abc")
PROD = run.Target(project="test-project", tenant=None)


def records(n: int) -> list[dict]:
    return plan_import(
        [
            account(email=f"u{i}@example.com", identities=[SourceIdentity("google", f"g{i}", None)])
            for i in range(n)
        ]
    ).records


def test_tenant_import_creates_missing_and_verifies(toolkit, capsys):
    fake = toolkit(FakeToolkit())
    recs = records(2)
    assert asyncio.run(run.import_accounts(TENANT, recs)) is True

    lookup1, create, _ = fake.requests
    assert create.url.path == "/v1/projects/test-project/tenants/rehearsal-abc/accounts:batchCreate"
    assert lookup1.url.path == "/v1/projects/test-project/accounts:lookup"
    assert json.loads(lookup1.content)["tenantId"] == "rehearsal-abc"
    sent = json.loads(create.content)
    assert sent["hashAlgorithm"] == "BCRYPT"
    assert sent["allowOverwrite"] is False
    assert sent["sanityCheck"] is True
    assert sent["tenantId"] == "rehearsal-abc"
    assert create.headers["Authorization"] == "Bearer user-token"
    assert create.headers["x-goog-user-project"] == "test-project"

    out = capsys.readouterr().out
    assert "대상 2명 중 Firebase에 있음 2명" in out
    assert "google.com\t2" in out
    assert "@" not in out


def test_production_uses_project_paths_without_tenant(toolkit):
    fake = toolkit(FakeToolkit())
    assert asyncio.run(run.import_accounts(PROD, records(1))) is True
    create = fake.requests[1]
    assert create.url.path == "/v1/projects/test-project/accounts:batchCreate"
    assert "tenantId" not in json.loads(create.content)


def test_rerun_skips_existing_and_never_overwrites(toolkit):
    recs = records(2)
    fake = toolkit(FakeToolkit(existing={recs[0]["localId"]}))
    assert asyncio.run(run.import_accounts(TENANT, recs)) is True
    sent = json.loads(fake.requests[1].content)["users"]
    assert [u["localId"] for u in sent] == [recs[1]["localId"]]

    # 모두 있으면 넣지 않는다
    fake.requests.clear()
    assert asyncio.run(run.import_accounts(TENANT, recs)) is True
    assert all(r.url.path.endswith("accounts:lookup") for r in fake.requests)


def test_rejected_members_fail_without_printing_ids(toolkit, capsys):
    recs = records(2)
    toolkit(FakeToolkit(reject={recs[1]["localId"]}))
    assert asyncio.run(run.import_accounts(TENANT, recs)) is False
    out = capsys.readouterr().out
    assert "bad *\t1" in out
    assert recs[1]["localId"] not in out


def test_http_error_is_upstream(toolkit):
    toolkit(lambda request: httpx.Response(403, json={"error": {"message": "PERMISSION_DENIED"}}))
    with pytest.raises(run.UpstreamUnavailable, match="lookup 403 PERMISSION_DENIED"):
        asyncio.run(run.import_accounts(TENANT, records(1)))


def test_uses_metadata_token_without_env(monkeypatch):
    from app.integrations.firebase import accounts

    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if str(request.url) == accounts.METADATA_TOKEN_URL:
            return httpx.Response(200, json={"access_token": "sa-token", "expires_in": 3599})
        return httpx.Response(200, json={})

    monkeypatch.delenv(run.TOKEN_ENV, raising=False)
    monkeypatch.setattr(accounts, "_token", None)
    monkeypatch.setattr(run, "_transport", httpx.MockTransport(handler))
    asyncio.run(run.import_accounts(TENANT, []))
    assert seen == []  # 대상이 없으면 조회도 하지 않는다

    asyncio.run(run.import_accounts(TENANT, records(1)))
    lookup = next(r for r in seen if r.url.path.endswith("accounts:lookup"))
    assert lookup.headers["Authorization"] == "Bearer sa-token"
    assert "x-goog-user-project" not in lookup.headers


@pytest.mark.parametrize(
    ("tenant", "production", "project", "database_url", "message"),
    [
        (None, False, "p", None, "하나만"),
        ("t", True, "p", None, "하나만"),
        ("t", False, None, None, "FIREBASE_PROJECT_ID"),
        (None, True, "p", None, "DATABASE_URL"),
    ],
    ids=["no-target", "both-targets", "no-project", "production-needs-db"],
)
def test_apply_requires_explicit_target(
    monkeypatch, capsys, tenant, production, project, database_url, message
):
    monkeypatch.setattr(settings, "firebase_project_id", project)
    monkeypatch.setattr(settings, "database_url", database_url)
    code = asyncio.run(run.main("postgresql://unused/db", True, tenant, production))
    assert code == 1
    assert message in capsys.readouterr().out


def test_uid_is_canonical_uuid_string():
    uid = UUID("00000000-0000-4000-8000-0000000000AB".lower())
    assert to_record(account(id=uid))["localId"] == "00000000-0000-4000-8000-0000000000ab"
