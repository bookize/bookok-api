"""소장 도서관 조회. 정보나루 호출 규칙은 app/integrations/data4library/client.py.

동네(dtl_region)는 개인정보라 로그에 남기지 않는다.
"""

import asyncio
import math
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from app.core.errors import UpstreamUnavailable
from app.integrations.data4library import client as data4library

from .schemas import Holding, LibrariesResponse, Library, LibraryItem

KST = ZoneInfo("Asia/Seoul")
LIMIT = 5
# 정보나루 일일 쿼터(추천 후보 조회와 공유)를 지키려고 결과를 기준일 동안 메모리에 둔다.
# 키에 동네가 들어가므로 로그에 남기지 않는다. 상한을 넘으면 가장 오래 넣은 것부터 버린다.
CACHE_MAX_ENTRIES = 5000
_cache: dict[tuple[str, str], tuple[date, LibrariesResponse]] = {}


def _today() -> date:
    return datetime.now(KST).date()


async def get_libraries(isbn13: str, dtl_region: str) -> LibrariesResponse:
    """라우터용. 정보나루 장애는 오류 대신 status "unavailable"로 돌려준다.

    추천 결과 화면 전체를 깨지 않기 위해서다.
    """
    base_date = _today() - timedelta(days=1)  # 대출 가능 여부는 전날 기준으로 갱신된다
    key = (isbn13, dtl_region)
    hit = _cache.get(key)
    if hit is not None and hit[0] == base_date:
        return hit[1]
    try:
        holdings = await find_holdings(isbn13, dtl_region, LIMIT)
    except UpstreamUnavailable:
        return LibrariesResponse(status="unavailable", base_date=base_date, libraries=[])
    items = [
        LibraryItem(
            name=h.library.name,
            address=h.library.address,
            homepage=h.library.homepage,
            latitude=h.library.latitude,
            longitude=h.library.longitude,
            loan_available=h.loan_available,
        )
        for h in holdings
    ]
    res = LibrariesResponse(status="ok" if items else "none", base_date=base_date, libraries=items)
    # 일부 도서관의 bookExist가 실패한 결과(loan_available=None)는 다음 요청에서 다시 확인한다.
    if all(item.loan_available is not None for item in items):
        _cache.pop(key, None)
        while len(_cache) >= CACHE_MAX_ENTRIES:
            _cache.pop(next(iter(_cache)))
        _cache[key] = (base_date, res)
    return res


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
    libs = body["response"].get("libs") or []
    if not isinstance(libs, list):
        raise UpstreamUnavailable("data4library", "libSrchByBook unexpected body")
    parsed = (_library(item.get("lib")) if isinstance(item, dict) else None for item in libs)
    libraries = [lib for lib in parsed if lib is not None][:limit]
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
    result = body["response"].get("result")
    if not isinstance(result, dict):
        return None, None
    return _flag(result.get("hasBook")), _flag(result.get("loanAvailable"))


def _library(lib: object) -> Library | None:
    """libCode·libName이 없는 등 형식이 어긋난 항목은 None(건너뜀)."""
    if not isinstance(lib, dict) or not lib.get("libCode") or not lib.get("libName"):
        return None
    return Library(
        lib_code=str(lib["libCode"]),
        name=str(lib["libName"]),
        address=_str_or_none(lib.get("address")) or "",
        homepage=_str_or_none(lib.get("homepage")),
        latitude=_to_float(lib.get("latitude")),
        longitude=_to_float(lib.get("longitude")),
    )


def _flag(value: object) -> bool | None:
    if value is True or (isinstance(value, str) and value.upper() == "Y"):
        return True
    if value is False or (isinstance(value, str) and value.upper() == "N"):
        return False
    return None


def _str_or_none(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _to_float(value: object) -> float | None:
    """정보나루는 좌표를 문자열로 주고, 빈 값이 올 수 있다. NaN·무한대·bool은 None."""
    if isinstance(value, bool) or not isinstance(value, str | int | float):
        return None
    try:
        number = float(value)
    except ValueError:
        return None
    return number if math.isfinite(number) else None
