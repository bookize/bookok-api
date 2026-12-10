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

import ipaddress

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


def ip_bucket(ip: str) -> str:
    """호출 제한에서 한 사용자로 셀 단위. IPv6는 /64 대역으로 묶는다.

    IPv6 사용자는 보통 /64 하나를 받아 그 안에서 주소를 거의 마음대로 바꿀 수 있으므로,
    주소마다 세면 사용자 한도를 우회한다. IPv4와 IPv6에 담긴 IPv4(`::ffff:a.b.c.d`)는 주소 그대로,
    IP로 읽히지 않는 값(`unknown`, 테스트 클라이언트 이름 등)은 원래 문자열을 쓴다.
    """
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return ip
    if isinstance(addr, ipaddress.IPv6Address):
        if addr.ipv4_mapped:
            return str(addr.ipv4_mapped)
        return str(ipaddress.IPv6Network(f"{addr}/64", strict=False))
    return str(addr)
