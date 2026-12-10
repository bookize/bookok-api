import pytest
from starlette.requests import Request

from app.core.client_ip import client_ip, ip_bucket


def make_request(*xff: str, peer: str = "169.254.1.1") -> Request:
    headers = [(b"x-forwarded-for", v.encode()) for v in xff]
    return Request({"type": "http", "headers": headers, "client": (peer, 1234)})


def test_local_ignores_forwarded_header():
    assert client_ip(make_request("9.9.9.9"), trusted_hops=0) == "169.254.1.1"


@pytest.mark.parametrize(
    ("xff", "hops", "expected"),
    [
        (["203.0.113.1"], 1, "203.0.113.1"),  # Cloud Run 직접
        (["9.9.9.9, 203.0.113.1"], 1, "203.0.113.1"),  # 클라이언트가 넣은 왼쪽 값은 무시
        (["9.9.9.9", "203.0.113.1"], 1, "203.0.113.1"),  # 헤더가 여러 줄이어도 순서대로 잇는다
        (["203.0.113.1, 34.120.0.1"], 2, "203.0.113.1"),  # 로드밸런서 → Cloud Run
        (["9.9.9.9, 203.0.113.1, 34.120.0.1"], 2, "203.0.113.1"),
    ],
)
def test_uses_rightmost_trusted_hop(xff, hops, expected):
    assert client_ip(make_request(*xff), trusted_hops=hops) == expected


def test_falls_back_to_peer_when_chain_is_shorter_than_trusted_hops():
    """믿는 프록시를 거치지 않은 요청은 위조 가능한 헤더 대신 TCP 상대 주소를 쓴다."""
    assert client_ip(make_request(), trusted_hops=1) == "169.254.1.1"
    assert client_ip(make_request("9.9.9.9"), trusted_hops=2) == "169.254.1.1"


@pytest.mark.parametrize(
    ("ip", "bucket"),
    [
        ("203.0.113.7", "203.0.113.7"),  # IPv4는 그대로
        ("2001:db8:1:2:aaaa::1", "2001:db8:1:2::/64"),
        ("2001:db8:1:2:ffff:ffff:ffff:ffff", "2001:db8:1:2::/64"),  # 같은 /64
        ("2001:DB8:1:2::1", "2001:db8:1:2::/64"),  # 표기가 달라도 같은 대역
        ("::ffff:203.0.113.7", "203.0.113.7"),  # IPv6에 담긴 IPv4
        ("unknown", "unknown"),
        ("testclient", "testclient"),
    ],
)
def test_ip_bucket(ip, bucket):
    assert ip_bucket(ip) == bucket


def test_ip_bucket_separates_different_slash64():
    assert ip_bucket("2001:db8:1:2::1") != ip_bucket("2001:db8:1:3::1")
