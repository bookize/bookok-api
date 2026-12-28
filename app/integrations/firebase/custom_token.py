"""Firebase 커스텀 토큰 발급(웹 카카오 로그인, docs/09-shared-backend.md 2장).

키 파일을 쓰지 않고 IAM Credentials `signJwt`로 서명한다. 서비스 계정이 자기 자신에게
`roles/iam.serviceAccountTokenCreator`를 가져야 한다. 서비스 계정 이메일은 메타데이터 서버에서
받는다. uid, 토큰, 응답 본문은 로그와 오류 메시지에 남기지 않는다.
https://firebase.google.com/docs/auth/admin/create-custom-tokens
"""

import json
import time

import httpx

from app.core.errors import UpstreamUnavailable

from . import accounts

METADATA_EMAIL_URL = (
    "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/email"
)
SIGN_URL = "https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/{email}:signJwt"
AUDIENCE = (
    "https://identitytoolkit.googleapis.com/google.identity.identitytoolkit.v1.IdentityToolkit"
)
TTL_SECONDS = 3600  # Firebase가 허용하는 최대

_email: str | None = None  # 실행 중에 바뀌지 않으므로 한 번만 받는다


async def _service_account_email() -> str:
    global _email
    if _email is not None:
        return _email
    async with httpx.AsyncClient(
        timeout=accounts.TIMEOUT_SECONDS, transport=accounts._transport
    ) as client:
        try:
            resp = await client.get(METADATA_EMAIL_URL, headers={"Metadata-Flavor": "Google"})
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise UpstreamUnavailable("firebase", "metadata email") from exc
    email = resp.text.strip()
    if not email:
        raise UpstreamUnavailable("firebase", "metadata email")
    _email = email
    return email


async def issue(uid: str) -> str:
    """`uid`로 로그인하는 커스텀 토큰. 웹이 `signInWithCustomToken`에 넣는다."""
    email = await _service_account_email()
    now = int(time.time())
    claims = {
        "iss": email,
        "sub": email,
        "aud": AUDIENCE,
        "uid": uid,
        "iat": now,
        "exp": now + TTL_SECONDS,
    }
    data = await accounts.post_json(
        SIGN_URL.format(email=email), {"payload": json.dumps(claims)}, "signJwt"
    )
    token = data.get("signedJwt")
    if not isinstance(token, str) or not token:
        raise UpstreamUnavailable("firebase", "signJwt")
    return token
