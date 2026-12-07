"""로그에 개인정보·민감 정보가 남지 않게 하는 필터.

uvicorn access 로그는 기본으로 클라이언트 IP와 쿼리 문자열까지 남긴다
(`203.0.113.7:50000 - "GET /api/books/.../libraries?region=11010 HTTP/1.1" 200`).
앱이 뜰 때 필터를 걸어 클라이언트 주소 자리를 `-`로 바꾸고 쿼리 문자열을 지운다.
httpx는 INFO에서 요청 URL(정보나루 authKey·지역 파라미터 포함)을 남기므로 WARNING으로 올린다.
`--no-access-log`로 띄우면 access log 자체가 없어 access 필터가 필요 없다.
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


class StripQueryString(logging.Filter):
    """uvicorn access 로그의 문자열 인자에서 '?' 뒤(쿼리)를 지운다.

    uvicorn이 인자 모양을 바꿔도 새지 않게, 위치를 가정하지 않고 모든 문자열 인자에 적용한다.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(_strip(a) for a in record.args)
        elif isinstance(record.args, dict):  # 인자가 매핑 하나면 dict로 저장된다(%(path)s 형식)
            record.args = {k: _strip(v) for k, v in record.args.items()}
        return True


def _strip(value: object) -> object:
    return value.split("?", 1)[0] if isinstance(value, str) else value


def install_log_filters() -> None:
    """여러 번 불려도(--reload) 필터는 각각 한 번만 단다."""
    access = logging.getLogger(ACCESS_LOGGER)
    if not any(isinstance(f, MaskClientAddress) for f in access.filters):
        access.addFilter(MaskClientAddress())
    if not any(isinstance(f, StripQueryString) for f in access.filters):
        access.addFilter(StripQueryString())
    logging.getLogger("httpx").setLevel(logging.WARNING)
