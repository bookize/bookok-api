"""키즈 Supabase 회원 → Firebase(Identity Platform) 가져오기(#53, transform.py 규칙).

    # 시험 실행(기본): 원본만 읽고 건수를 낸다. Firebase를 부르지 않는다
    uv run python -m jobs.import_kids_firebase --source <복원한 키즈 백업 DB>
    # 리허설: 테스트 테넌트에 넣는다
    uv run python -m jobs.import_kids_firebase --source ... --apply --tenant <테넌트 id>
    # 실제: 운영 프로젝트(테넌트 없음)에 넣는다. DATABASE_URL 필수
    uv run python -m jobs.import_kids_firebase --source ... --apply --production

- 프로젝트는 `FIREBASE_PROJECT_ID`. 액세스 토큰은 `FIREBASE_ADMIN_ACCESS_TOKEN`이 있으면 그 값
  (로컬: `gcloud auth print-access-token`, Firebase Authentication Admin 권한 필요), 없으면
  Cloud Run 메타데이터 서버에서 받는다
- `DATABASE_URL`이 있으면 공용 API에서 이미 탈퇴한 회원(`account_deletion_tasks`)과 탈퇴 유예 중인
  회원(`users.deleted_at`)을 뺀다
- 이미 있는 uid는 건너뛰고(`accounts:lookup`) 없는 회원만 넣으며 덮어쓰지 않는다. 그래서 여러 번
  실행해도 되고, 덤프 뒤 옛 앱에서 가입한 회원은 새 덤프로 다시 돌리면 들어간다
- 넣은 뒤 다시 조회해 들어간 회원 수와 로그인 방법별 연결 수를 확인한다

출력은 건수와 오류 종류뿐이다. 회원 값·uid·이메일은 출력하지 않는다.
"""

import json
import os
import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import httpx
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection
from sqlalchemy.pool import NullPool

from app.core import db
from app.core.config import settings
from app.core.errors import UpstreamUnavailable
from app.integrations.firebase import accounts as firebase_accounts
from jobs.import_kids_firebase.transform import (
    ImportAbort,
    SourceAccount,
    SourceIdentity,
    plan_import,
)

BASE_URL = "https://identitytoolkit.googleapis.com/v1/projects/{project}"
TOKEN_ENV = "FIREBASE_ADMIN_ACCESS_TOKEN"  # noqa: S105  환경 변수 이름
BATCH_CREATE_MAX = 1000  # accounts:batchCreate 한 번에 넣을 수 있는 회원 수
LOOKUP_MAX = 100
TIMEOUT_SECONDS = 30.0

# 테스트에서 httpx.MockTransport로 바꿔 끼운다
_transport: httpx.AsyncBaseTransport | None = None

READ_ACCOUNTS = """
SELECT coalesce(jsonb_agg(to_jsonb(t)), '[]')::text FROM (
  SELECT u.id, u.email, u.email_confirmed_at IS NOT NULL AS email_confirmed,
         u.encrypted_password, u.created_at, u.last_sign_in_at,
         coalesce(u.banned_until > now(), false) AS banned,
         u.deleted_at IS NOT NULL AS auth_deleted,
         coalesce(p.is_active = false OR p.unlinked_at IS NOT NULL, false) AS withdrawn,
         (SELECT coalesce(jsonb_agg(jsonb_build_array(
                   i.provider, i.provider_id, i.identity_data->>'email')), '[]')
            FROM auth.identities i WHERE i.user_id = u.id) AS identities
  FROM auth.users u LEFT JOIN public.profiles p ON p.id = u.id
) t
"""


@dataclass(frozen=True)
class Target:
    project: str
    tenant: str | None  # None이면 운영 프로젝트 자체

    @property
    def label(self) -> str:
        return f"테넌트 {self.tenant}" if self.tenant else f"운영 프로젝트 {self.project}"

    def url(self, method: str) -> str:
        base = BASE_URL.format(project=self.project)
        if self.tenant and method == "batchCreate":
            return f"{base}/tenants/{self.tenant}/accounts:{method}"
        return f"{base}/accounts:{method}"

    def body(self, **fields: Any) -> dict[str, Any]:
        return {**fields, "tenantId": self.tenant} if self.tenant else fields


# ── 원본 ─────────────────────────────────────────────────────────────────────


def _dt(value: str | None) -> datetime | None:
    return None if value is None else datetime.fromisoformat(value)


async def read_accounts(source: AsyncConnection) -> list[SourceAccount]:
    rows = json.loads((await source.execute(text(READ_ACCOUNTS))).scalar_one())
    accounts = []
    for r in rows:
        created_at = _dt(r["created_at"])
        if created_at is None:
            raise ImportAbort("가입 시각 없는 회원이 있다")
        accounts.append(
            SourceAccount(
                id=UUID(r["id"]),
                email=r["email"] or None,
                email_confirmed=r["email_confirmed"],
                password_hash=r["encrypted_password"],
                created_at=created_at,
                last_sign_in_at=_dt(r["last_sign_in_at"]),
                banned=r["banned"],
                auth_deleted=r["auth_deleted"],
                withdrawn=r["withdrawn"],
                identities=[SourceIdentity(p, pid, email) for p, pid, email in r["identities"]],
            )
        )
    return accounts


# 공용 API에서 탈퇴한 회원: 삭제 목록(완료 포함)과 탈퇴 유예 중인 회원(아직 목록에 없음)
READ_DELETION_REQUESTED = """
SELECT coalesce(array_agg(subject), '{}') FROM (
  SELECT subject FROM account_deletion_tasks
  UNION SELECT id::text FROM users WHERE deleted_at IS NOT NULL
) t
"""


async def read_deletion_requested() -> frozenset[UUID] | None:
    """공용 API에서 탈퇴한 회원(삭제 목록, 탈퇴 유예 중). DATABASE_URL이 없으면 None."""
    if not settings.database_url:
        return None
    engine = db.make_engine(db.normalize_database_url(settings.database_url), poolclass=NullPool)
    try:
        async with engine.connect() as conn:
            subjects = (await conn.execute(text(READ_DELETION_REQUESTED))).scalar_one()
    finally:
        await engine.dispose()
    ids = set()
    for subject in subjects:
        try:
            ids.add(UUID(subject))
        except ValueError:
            continue  # 일반 Firebase uid
    return frozenset(ids)


# ── Firebase ─────────────────────────────────────────────────────────────────

_SENSITIVE = re.compile(
    r"[^\s@]+@[^\s@]+|[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
    r"|\d{5,}"
)


def error_kind(message: Any) -> str:
    """Firebase 오류 메시지에서 이메일·uid·번호를 지운 종류만(출력용)."""
    if not isinstance(message, str):
        return "unknown"
    return _SENSITIVE.sub("*", message)[:80]


async def _headers(client: httpx.AsyncClient, target: Target) -> dict[str, str]:
    token = os.environ.get(TOKEN_ENV)
    if token:
        # 사용자 계정 토큰은 요금·할당량을 매길 프로젝트를 밝혀야 한다
        return {"Authorization": f"Bearer {token}", "x-goog-user-project": target.project}
    return {"Authorization": f"Bearer {await firebase_accounts.access_token(client)}"}


async def _post(
    client: httpx.AsyncClient, target: Target, method: str, body: dict[str, Any]
) -> dict[str, Any]:
    try:
        resp = await client.post(
            target.url(method), json=body, headers=await _headers(client, target)
        )
    except httpx.HTTPError as exc:
        raise UpstreamUnavailable("firebase", method) from exc
    if resp.status_code != 200:
        try:
            detail = resp.json()["error"]["message"]
        except (ValueError, KeyError, TypeError):
            detail = None
        raise UpstreamUnavailable("firebase", f"{method} {resp.status_code} {error_kind(detail)}")
    try:
        data = resp.json()
    except ValueError as exc:
        raise UpstreamUnavailable("firebase", f"{method} not json") from exc
    return data if isinstance(data, dict) else {}


async def lookup(
    client: httpx.AsyncClient, target: Target, uids: list[str]
) -> tuple[set[str], Counter[str]]:
    """있는 uid와, 그 회원들의 로그인 방법별 연결 수(providerId → 건수)."""
    found: set[str] = set()
    linked: Counter[str] = Counter()
    for i in range(0, len(uids), LOOKUP_MAX):
        data = await _post(client, target, "lookup", target.body(localId=uids[i : i + LOOKUP_MAX]))
        for user in data.get("users", []):
            found.add(user["localId"])
            if user.get("passwordHash"):
                linked["password"] += 1
            for info in user.get("providerUserInfo", []):
                if info.get("providerId") != "password":
                    linked[info.get("providerId", "unknown")] += 1
    return found, linked


async def batch_create(
    client: httpx.AsyncClient, target: Target, records: list[dict[str, Any]]
) -> Counter[str]:
    """회원을 넣고 실패한 회원의 오류 종류별 건수를 돌려준다. 덮어쓰지 않는다."""
    errors: Counter[str] = Counter()
    for i in range(0, len(records), BATCH_CREATE_MAX):
        chunk = records[i : i + BATCH_CREATE_MAX]
        data = await _post(
            client,
            target,
            "batchCreate",
            target.body(
                users=chunk, hashAlgorithm="BCRYPT", sanityCheck=True, allowOverwrite=False
            ),
        )
        for item in data.get("error", []):
            errors[error_kind(item.get("message"))] += 1
    return errors


# ── 실행 ─────────────────────────────────────────────────────────────────────


def _print_counts(title: str, counts: Counter[str]) -> None:
    print(title)
    for key, value in sorted(counts.items()):
        print(f"  {key}\t{value}")


async def import_accounts(target: Target, records: list[dict[str, Any]]) -> bool:
    """없는 회원만 넣고 다시 조회해 확인한다. 모두 들어갔으면 True."""
    uids = [r["localId"] for r in records]
    async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS, transport=_transport) as client:
        existing, _ = await lookup(client, target, uids)
        todo = [r for r in records if r["localId"] not in existing]
        print(f"이미 있음(건너뜀)\t{len(existing)}")
        print(f"넣을 회원\t{len(todo)}")
        errors = await batch_create(client, target, todo) if todo else Counter()
        found, linked = await lookup(client, target, uids)

    if errors:
        _print_counts("넣지 못한 회원(오류 종류별)", errors)
    print(f"확인: 대상 {len(uids)}명 중 Firebase에 있음 {len(found)}명")
    _print_counts("확인: 로그인 방법별 연결", linked)
    return not errors and len(found) == len(uids)


async def main(source_url: str, apply: bool, tenant: str | None, production: bool) -> int:
    project = settings.firebase_project_id
    if apply:
        if bool(tenant) == production:
            print("--apply에는 --tenant <id>나 --production 중 하나만 준다")
            return 1
        if not project:
            print("FIREBASE_PROJECT_ID가 없다")
            return 1
        if production and not settings.database_url:
            print("--production에는 DATABASE_URL이 필요하다(이미 탈퇴한 회원을 빼기 위해)")
            return 1

    deletion_requested = await read_deletion_requested()
    engine = db.make_engine(db.normalize_database_url(source_url), poolclass=NullPool)
    try:
        async with engine.connect() as source:
            accounts = await read_accounts(source)
        plan = plan_import(accounts, deletion_requested or frozenset())
    except ImportAbort as exc:
        print(f"가져오기 중단(아무것도 넣지 않음): {exc}")
        return 1
    except DBAPIError as exc:
        print(f"가져오기 중단(아무것도 넣지 않음): DB 오류 {type(exc.orig).__name__}")
        return 1
    finally:
        await engine.dispose()

    print(f"원본 회원\t{len(accounts)}")
    print(f"가져올 회원\t{len(plan.records)}")
    if deletion_requested is None:
        print("DATABASE_URL이 없어 공용 API 탈퇴 회원은 확인하지 않음")
    _print_counts("가져오지 않음(사유별)", plan.skipped)
    _print_counts("로그인 방법별", plan.providers)

    if not apply:
        print("시험 실행이라 Firebase를 부르지 않음(넣으려면 --apply와 --tenant 또는 --production)")
        return 0

    target = Target(project=project or "", tenant=tenant)
    print(f"대상: {target.label}")
    try:
        ok = await import_accounts(target, plan.records)
    except UpstreamUnavailable as exc:
        print(f"Firebase 오류: {exc}")
        return 1
    print("완료" if ok else "일부 실패(다시 실행하면 없는 회원만 넣는다)")
    return 0 if ok else 1
