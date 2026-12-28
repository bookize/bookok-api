"""웹 카카오 로그인(#119, docs/09-shared-backend.md 2장).

앱은 카카오 SDK의 ID 토큰을 Firebase `oidc.kakao`에 바로 넘기지만, `oidc.kakao`에는 클라이언트 ID를
하나(네이티브 앱 키)만 넣을 수 있어 웹은 서버가 카카오를 확인하고 커스텀 토큰을 발급한다.
같은 사람이 앱과 웹에서 같은 uid를 쓰도록 `oidc.kakao` + 회원번호로 계정을 찾고, 없으면 그 연결을
넣어 만든다. 코드·토큰·회원번호·uid는 로그에 남기지 않는다.
"""

from uuid import UUID, uuid5

from app.core.config import settings
from app.core.errors import AccountDisabled, InvalidField, KakaoLoginFailed, UpstreamUnavailable
from app.integrations.firebase import accounts, custom_token
from app.integrations.kakao import client as kakao

from .schemas import KakaoLoginRequest, KakaoLoginResponse

PROVIDER_ID = "oidc.kakao"
# 웹에서 처음 가입한 카카오 회원의 uid를 정하는 고정 값. 바꾸면 안 된다
_UID_NAMESPACE = UUID("603cb4d3-a8fd-51e3-8554-eb5bad78a0c2")


def require_configured() -> None:
    """설정이 없으면 꺼져 있다(503)."""
    if not (settings.kakao_rest_api_key and settings.kakao_redirect_uris):
        raise UpstreamUnavailable("kakao", "not configured")
    if not settings.firebase_project_id:
        raise UpstreamUnavailable("firebase", "not configured")


def kakao_uid(member_number: str) -> str:
    """새 카카오 회원의 uid. 회원번호로 정해져 동시에 요청해도 계정이 둘 생기지 않는다."""
    return str(uuid5(_UID_NAMESPACE, f"kakao:{member_number}"))


async def kakao_login(req: KakaoLoginRequest) -> KakaoLoginResponse:
    if req.redirect_uri not in settings.kakao_redirect_uris:
        raise InvalidField("redirectUri")
    try:
        member_number = await kakao.member_number(req.code, req.redirect_uri, req.nonce)
    except kakao.KakaoLoginRejected as exc:
        raise KakaoLoginFailed from exc
    account = await _find_or_create(member_number)
    if account.disabled:
        raise AccountDisabled
    # 탈퇴 유예 회원에게도 발급한다. 이후 /me 등이 다른 로그인처럼 403 account_deleted를 준다
    return KakaoLoginResponse(custom_token=await custom_token.issue(account.uid))


async def _find_or_create(member_number: str) -> accounts.LinkedAccount:
    account = await accounts.find_linked_account(PROVIDER_ID, member_number)
    if account is None:
        # 이메일은 넣지 않는다. 같은 이메일의 다른 회원과 자동으로 합치지 않는다
        await accounts.create_linked_account(kakao_uid(member_number), PROVIDER_ID, member_number)
        # 그사이 앱이나 다른 요청이 먼저 만들었을 수 있어 실제로 연결된 계정을 다시 찾는다
        account = await accounts.find_linked_account(PROVIDER_ID, member_number)
    if account is None:
        raise UpstreamUnavailable("firebase", "create")
    return account
