"""uvicorn access log에서 클라이언트 IP를 가린다.

IP는 저장·로그하지 않는 것이 원칙이다(익명 집계). 그런데 uvicorn은 기본으로
`203.0.113.7:50000 - "POST /api/feedback HTTP/1.1" 204`처럼 클라이언트 주소를 남긴다.
앱이 뜰 때 이 필터를 걸어 주소 자리를 `-`로 바꾼다. 요청 경로·상태 코드 로그는 그대로 둔다.
`--no-access-log`로 띄우면 access log 자체가 없어 이 필터가 필요 없다.
"""

import logging

ACCESS_LOGGER = "uvicorn.access"


class MaskClientAddress(logging.Filter):
    """uvicorn access 레코드 args의 첫 값(client_addr)을 `-`로 바꾼다."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) == 5:
            record.args = ("-", *args[1:])
        return True


def install_access_log_filter() -> None:
    """여러 번 불러도 한 번만 걸린다(addFilter는 같은 필터를 중복 추가하지 않는다)."""
    logging.getLogger(ACCESS_LOGGER).addFilter(_FILTER)


_FILTER = MaskClientAddress()
