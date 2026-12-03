"""소장 도서관 조회. 정보나루 호출 규칙은 docs/05-roles.md.

동네(dtl_region)는 개인정보라 로그에 남기지 않는다.
"""

import asyncio

from app.core.errors import UpstreamUnavailable
from app.integrations.data4library import client as data4library

from .schemas import Holding, Library


async def find_holdings(isbn13: str, dtl_region: str, limit: int = 5) -> list[Holding]:
    """libSrchByBook(isbn, region=dtl_region 앞 2자리, dtl_region, pageSize=limit) 후
    도서관마다 bookExist를 병렬로 불러 hasBook이 아닌 곳은 뺀다.

    hasBook·loanAvailable은 Y/true → True, N/false → False, 그 밖은 None으로 읽는다.
    libSrchByBook이 실패하면 UpstreamUnavailable을 그대로 던지고,
    bookExist 한 건이 실패하면 그 도서관만 loan_available=None으로 남긴다.
    """
    body = await data4library.call(
        "libSrchByBook",
        {"isbn": isbn13, "region": dtl_region[:2], "dtl_region": dtl_region, "pageSize": limit},
    )
    # 정보나루가 pageSize보다 많이 줘도 bookExist는 limit회까지만 부른다(책 한 권당 최대 6회).
    libraries = [_library(item["lib"]) for item in body["response"].get("libs") or []][:limit]
    flags = await asyncio.gather(*(_book_exist(lib.lib_code, isbn13) for lib in libraries))
    return [
        Holding(library=lib, loan_available=loan_available)
        for lib, (has_book, loan_available) in zip(libraries, flags, strict=True)
        if has_book is not False
    ]


async def _book_exist(lib_code: str, isbn13: str) -> tuple[bool | None, bool | None]:
    try:
        body = await data4library.call("bookExist", {"libCode": lib_code, "isbn13": isbn13})
    except UpstreamUnavailable:
        return None, None
    result = body["response"].get("result") or {}
    return _flag(result.get("hasBook")), _flag(result.get("loanAvailable"))


def _library(lib: dict) -> Library:
    return Library(
        lib_code=lib["libCode"],
        name=lib["libName"],
        address=lib.get("address") or "",
        homepage=lib.get("homepage") or None,
        latitude=_to_float(lib.get("latitude")),
        longitude=_to_float(lib.get("longitude")),
    )


def _flag(value: object) -> bool | None:
    if value is True or (isinstance(value, str) and value.upper() == "Y"):
        return True
    if value is False or (isinstance(value, str) and value.upper() == "N"):
        return False
    return None


def _to_float(value: object) -> float | None:
    """정보나루는 좌표를 문자열로 주고, 빈 값이 올 수 있다."""
    if not isinstance(value, str | int | float):
        return None
    try:
        return float(value)
    except ValueError:
        return None
