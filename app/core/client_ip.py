"""호출 제한에 쓸 실제 사용자 IP. 저장·로그하지 않는다.

Cloud Run 앞단(Google 프런트엔드)과 로드밸런서는 받은 요청의 출발 주소를 `X-Forwarded-For` 오른쪽에
덧붙인다. 왼쪽 값은 클라이언트가 마음대로 넣을 수 있으므로, 믿을 수 있는 프록시가 덧붙인 오른쪽
`TRUSTED_PROXY_HOPS`개만 본다.

- 0(로컬): 헤더를 보지 않고 TCP 상대 주소를 쓴다
- 1(Cloud Run 직접): 맨 오른쪽 값
- 2(외부 HTTPS 로드밸런서 → Cloud Run): 오른쪽에서 두 번째 값(맨 오른쪽은 로드밸런서 주소)

uvicorn `--forwarded-allow-ips='*'`는 쓰지 않는다. 그러면 uvicorn이 맨 왼쪽(위조 가능) 값을
`request.client`로 바꿔 놓는다.
"""

from fastapi import Request

from app.core.config import settings


def client_ip(request: Request, trusted_hops: int | None = None) -> str:
    hops = settings.trusted_proxy_hops if trusted_hops is None else trusted_hops
    peer = request.client.host if request.client else "unknown"
    if hops <= 0:
        return peer
    chain = [
        part.strip()
        for header in request.headers.getlist("x-forwarded-for")
        for part in header.split(",")
        if part.strip()
    ]
    if len(chain) < hops:
        # 믿는 프록시를 거치지 않은 요청이다. 위조 가능한 값 대신 TCP 상대 주소를 쓴다.
        return peer
    return chain[-hops]
