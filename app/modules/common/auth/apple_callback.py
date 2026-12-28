"""키즈 Android 앱의 Apple 로그인 결과를 앱으로 넘긴다(iOS는 네이티브 로그인이라 쓰지 않는다).

이메일을 요청하면 Apple은 결과를 form_post로만 보내서 앱이 직접 받을 수 없다. 여기서는 검증도
저장도 하지 않는다. `state`는 앱이, ID 토큰(`nonce` 포함)은 Firebase가, 코드는 Apple이 확인한다.
"""

from urllib.parse import parse_qs, urlencode

from app.core.errors import InvalidField

MAX_BODY_BYTES = 16 * 1024
_MAX_FIELDS = 20
# `user`(이름·이메일)는 앱이 쓰지 않으므로 주소에 넣지 않는다
_FORWARDED = ("state", "code", "id_token", "error")


def app_redirect_url(body: bytes) -> str:
    """패키지를 지정한 intent 주소라 같은 scheme을 등록한 다른 앱은 받지 못한다."""
    try:
        form = parse_qs(body.decode(), errors="strict", max_num_fields=_MAX_FIELDS)
    except ValueError as exc:  # UnicodeDecodeError 포함
        raise InvalidField("body") from exc
    if "state" not in form:
        raise InvalidField("state")
    query = urlencode({name: form[name][0] for name in _FORWARDED if name in form})
    return f"intent://apple-callback?{query}#Intent;scheme=com.bookok.kr;package=com.bookok.kr;end"
