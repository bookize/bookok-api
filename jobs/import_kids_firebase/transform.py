"""키즈 Supabase 회원 → Firebase(Identity Platform) 가져오기의 순수 변환 규칙(#53).

DB와 네트워크를 모르는 함수만 둔다. 원본 회원을 받아 `accounts:batchCreate`의 사용자 항목을 만든다.
오류 메시지에는 건수만 넣고 회원 값·id는 넣지 않는다.

- uid는 Supabase `auth.users.id` 문자열 그대로다(#47 결정 2). 서버의 `find_or_create_user`가
  UUID 형식 uid를 `users.id`로 이어 준다(docs/design.md '인증')
- 이메일 회원은 bcrypt 해시째 가져와 기존 비밀번호로 로그인된다
- 소셜 회원은 공급자 고유 ID(`rawId` = Supabase `identities.provider_id`)를 연결한다.
  카카오는 Identity Platform OIDC 제공자 `oidc.kakao`
- 탈퇴 회원(`profiles`의 `is_active`·`unlinked_at`)과 공용 API에서 이미 탈퇴한 회원은
  가져오지 않는다
"""

import base64
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID

# Supabase identities.provider → Firebase providerId. email은 공급자 항목이 아니라 비밀번호다
PROVIDER_IDS: dict[str, str] = {
    "google": "google.com",
    "apple": "apple.com",
    "kakao": "oidc.kakao",
}
EMAIL_PROVIDER = "email"
BCRYPT_PREFIXES = ("$2a$", "$2b$", "$2y$")


class ImportAbort(Exception):
    """계속할 수 없는 원본. 메시지는 건수만 담는다."""


@dataclass(frozen=True)
class SourceIdentity:
    provider: str  # Supabase identities.provider
    provider_id: str  # 공급자 고유 ID(Google·Apple sub, 카카오 회원번호), email이면 Supabase id
    email: str | None


@dataclass(frozen=True)
class SourceAccount:
    id: UUID
    email: str | None
    email_confirmed: bool
    password_hash: str | None
    created_at: datetime
    last_sign_in_at: datetime | None
    banned: bool  # banned_until이 지금보다 뒤
    auth_deleted: bool  # auth.users.deleted_at(Supabase 소프트 삭제)
    withdrawn: bool  # profiles.is_active = false 또는 unlinked_at 있음
    identities: list[SourceIdentity] = field(default_factory=list)


@dataclass
class ImportPlan:
    records: list[dict[str, Any]]  # batchCreate users 항목
    skipped: Counter[str]  # 가져오지 않은 사유별 건수
    providers: Counter[str]  # 가져올 회원의 로그인 방법별 건수(password 포함)


def _millis(value: datetime) -> str:
    return str(int(value.timestamp() * 1000))


def _bcrypt(value: str | None) -> str | None:
    """Supabase encrypted_password를 bcrypt 문자열로. 소셜 전용 회원은 빈 문자열이라 None."""
    if value is None or value == "":
        return None
    if not value.startswith(BCRYPT_PREFIXES):
        raise ImportAbort("bcrypt가 아닌 비밀번호 해시가 있다")
    return value


def to_record(account: SourceAccount) -> dict[str, Any]:
    """회원 1명을 batchCreate의 사용자 항목으로 바꾼다."""
    record: dict[str, Any] = {
        "localId": str(account.id),
        "createdAt": _millis(account.created_at),
    }
    if account.last_sign_in_at is not None:
        record["lastLoginAt"] = _millis(account.last_sign_in_at)
    if account.email:
        record["email"] = account.email.lower()
        record["emailVerified"] = account.email_confirmed
    if account.banned:
        record["disabled"] = True

    password_hash = _bcrypt(account.password_hash)
    if password_hash is not None:
        if not account.email:
            raise ImportAbort("이메일 없이 비밀번호만 있는 회원이 있다")
        # bcrypt는 솔트가 해시 문자열 안에 있다. 문자열 바이트를 그대로 base64로 보낸다
        record["passwordHash"] = base64.b64encode(password_hash.encode()).decode()

    infos: list[dict[str, Any]] = []
    for identity in account.identities:
        if identity.provider == EMAIL_PROVIDER:
            continue
        provider_id = PROVIDER_IDS.get(identity.provider)
        if provider_id is None:
            raise ImportAbort("지원하지 않는 로그인 제공자가 있다")
        if not identity.provider_id:
            raise ImportAbort("공급자 고유 ID가 없는 로그인 연결이 있다")
        info: dict[str, Any] = {"providerId": provider_id, "rawId": identity.provider_id}
        if identity.email:
            info["email"] = identity.email.lower()
        infos.append(info)
    if infos:
        record["providerUserInfo"] = infos
    return record


def login_methods(record: dict[str, Any]) -> list[str]:
    """가져온 회원이 쓸 수 있는 로그인 방법(건수 출력용)."""
    methods = [info["providerId"] for info in record.get("providerUserInfo", [])]
    if "passwordHash" in record:
        methods.append("password")
    return methods


def plan_import(
    accounts: list[SourceAccount], deletion_requested: frozenset[UUID] = frozenset()
) -> ImportPlan:
    """가져올 회원을 고르고 사용자 항목을 만든다. 계속할 수 없으면 ImportAbort."""
    records: list[dict[str, Any]] = []
    skipped: Counter[str] = Counter()
    providers: Counter[str] = Counter()
    for account in accounts:
        if account.auth_deleted:
            skipped["supabase_deleted"] += 1
            continue
        if account.withdrawn:
            skipped["withdrawn"] += 1
            continue
        if account.id in deletion_requested:
            skipped["deletion_requested"] += 1
            continue
        if not account.identities:
            raise ImportAbort("로그인 제공자 없는 회원이 있다")
        record = to_record(account)
        methods = login_methods(record)
        if not methods:
            # 이메일 제공자만 있고 비밀번호 해시가 없다: 가져와도 로그인할 방법이 없다
            raise ImportAbort("로그인할 방법이 없는 회원이 있다")
        providers.update(methods)
        records.append(record)

    _check_unique(records)
    return ImportPlan(records=records, skipped=skipped, providers=providers)


def _check_unique(records: list[dict[str, Any]]) -> None:
    """Firebase는 이메일 하나에 계정 하나다. 같은 이메일·공급자 ID가 둘이면 가져오기 전에 멈춘다."""
    emails = Counter(r["email"] for r in records if "email" in r)
    dup_emails = sum(1 for n in emails.values() if n > 1)
    if dup_emails:
        raise ImportAbort(f"이메일이 겹치는 회원 {dup_emails}건")
    links = Counter(
        (info["providerId"], info["rawId"])
        for r in records
        for info in r.get("providerUserInfo", [])
    )
    dup_links = sum(1 for n in links.values() if n > 1)
    if dup_links:
        raise ImportAbort(f"공급자 ID가 겹치는 로그인 연결 {dup_links}건")
