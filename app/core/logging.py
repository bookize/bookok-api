"""로그에 개인정보가 남지 않게 하는 필터.

uvicorn access 로그는 기본으로 쿼리 문자열까지 남긴다(소장 조회의 ?region=동네 코드).
httpx는 INFO에서 요청 URL(정보나루 authKey·지역 파라미터 포함)을 남긴다.
"""

import logging


class StripQueryString(logging.Filter):
    """uvicorn access 로그(client, method, path, http_version, status)의 path에서 쿼리를 지운다."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) == 5 and isinstance(args[2], str):
            record.args = (args[0], args[1], args[2].split("?", 1)[0], *args[3:])
        return True


def install_log_filters() -> None:
    """여러 번 불려도(--reload) 필터는 한 번만 단다."""
    access = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, StripQueryString) for f in access.filters):
        access.addFilter(StripQueryString())
    logging.getLogger("httpx").setLevel(logging.WARNING)
