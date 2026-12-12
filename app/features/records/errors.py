"""독서 기록 도메인 오류. 라우터가 HTTP 응답으로 바꾼다(404·409).

`bookId`가 없거나 남의 직접 입력 도서인 경우는 `app.core.errors.InvalidField("bookId")`(400)를 쓴다.
외부(예스24) 장애는 `UpstreamUnavailable`(503)이다.
"""


class RecordNotFound(Exception):
    """기록이 없거나 내 기록이 아니다. 존재 여부를 알리지 않으려고 둘을 구분하지 않는다. 404."""


class DuplicateRecord(Exception):
    """같은 책을 같은 날짜에 이미 기록했다(재독은 다른 날짜). 409."""


class BookNotFound(Exception):
    """예스24에 없는 ISBN이다. 404."""
