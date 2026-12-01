"""1단계 후보 조회 (BE-1)."""

import asyncio
import re
import unicodedata
from datetime import date, timedelta

from app.integrations.data4library import client as data4library

from .schemas import Candidate

PAGE_SIZE = 60
EXCLUDED_ADDITION_PREFIXES = ("5", "6", "7")  # 학습참고서(5·6)·아동(7)
_FIRST_VOL = re.compile(r"제?0*1권?")
_NON_WORD = re.compile(r"[\W_]+")


async def fetch_candidates(age: str, kdc: list[str], k: int = 30) -> list[Candidate]:
    """연령·분야별 최근 1년 인기 대출에서 후보 k권을 고른다.

    - 분야마다 loanItemSrch 1회(최대 3회, pageSize=60)
    - 후보는 분야 수와 상관없이 총 k권. 분야당 k // len(kdc)권(나머지는 앞 분야부터 1권씩)을
      대출순으로 고르고, 거른 뒤 부족한 분야의 몫은 다른 분야의 다음 순위로 채운다
    - 부가기호 첫 자리 5·6·7(학습참고서·아동)은 뺀다
    - (정규화한 서명, 저자)가 같으면 vol이 비었거나 1인 권, 그다음 대출이 많은 권만 남긴다
    - 최종 3권은 rank가 분야와 상관없이 유사도로 고른다(분야별 몫 없음)
    - 실패하면 UpstreamUnavailable("data4library")
    """
    if not kdc or k <= 0:
        return []
    start_dt = (date.today() - timedelta(days=365)).isoformat()
    bodies = await asyncio.gather(
        *(
            data4library.call(
                "loanItemSrch",
                {"age": age, "kdc": code, "startDt": start_dt, "pageSize": PAGE_SIZE},
            )
            for code in kdc
        )
    )
    per_field = [_dedupe_series(_filter(_parse_docs(body))) for body in bodies]
    return _allocate(per_field, k)


def _parse_docs(body: dict) -> list[Candidate]:
    """{"response": {"docs": [{"doc": {...}}]}} → Candidate. isbn13·숫자가 깨진 doc은 뺀다."""
    docs = body.get("response", {}).get("docs") or []
    out: list[Candidate] = []
    for item in docs:
        doc = item.get("doc", item) if isinstance(item, dict) else None
        if not isinstance(doc, dict):
            continue
        isbn13 = _text(doc.get("isbn13"))
        loan_count = _to_int(doc.get("loan_count"))
        ranking = _to_int(doc.get("ranking"))
        if not isbn13 or loan_count is None or ranking is None:
            continue
        out.append(
            Candidate(
                isbn13=isbn13,
                title=_text(doc.get("bookname")) or "",
                authors=_text(doc.get("authors")) or "",
                vol=_text(doc.get("vol")),
                class_no=_text(doc.get("class_no")),
                addition_symbol=_text(doc.get("addition_symbol")),
                loan_count=loan_count,
                ranking=ranking,
            )
        )
    return out


def _filter(cands: list[Candidate]) -> list[Candidate]:
    """부가기호 첫 자리 5·6·7 제외. 부가기호가 빈 책은 남긴다."""
    return [
        c
        for c in cands
        if not (c.addition_symbol and c.addition_symbol.startswith(EXCLUDED_ADDITION_PREFIXES))
    ]


def _dedupe_series(cands: list[Candidate]) -> list[Candidate]:
    """(정규화한 서명, 저자)마다 한 권. 1권(또는 권차 없음) 우선, 다음은 대출 많은 권.

    결과는 대출순(loan_count 내림차순, 같으면 ranking 오름차순, 같으면 응답 순서).
    """
    best: dict[tuple[str, str], Candidate] = {}
    for c in cands:
        key = _series_key(c)
        cur = best.get(key)
        if cur is None or _preference(c) < _preference(cur):
            best[key] = c
    return _loan_order(list(best.values()))


def _allocate(per_field: list[list[Candidate]], k: int) -> list[Candidate]:
    """분야마다 몫(k // n, 나머지는 앞 분야부터)을 대출순으로 고른다.

    모자란 몫은 분야 순서대로 한 권씩 돌아가며 다른 분야의 다음 순위로 채운다.
    """
    n = len(per_field)
    quotas = [k // n + (1 if i < k % n else 0) for i in range(n)]
    cursors = [0] * n
    picked: list[Candidate] = []
    seen_isbn: set[str] = set()
    seen_series: set[tuple[str, str]] = set()

    def take_next(i: int) -> bool:
        field = per_field[i]
        while cursors[i] < len(field):
            c = field[cursors[i]]
            cursors[i] += 1
            key = _series_key(c)
            if c.isbn13 in seen_isbn or key in seen_series:
                continue  # 다른 분야에서 이미 고른 책
            seen_isbn.add(c.isbn13)
            seen_series.add(key)
            picked.append(c)
            return True
        return False

    for i, quota in enumerate(quotas):
        for _ in range(quota):
            if not take_next(i):
                break

    # 부족분: 분야 순서대로 한 권씩 돌아가며 채운다.
    while len(picked) < k:
        progressed = False
        for i in range(n):
            if len(picked) >= k:
                break
            progressed = take_next(i) or progressed
        if not progressed:
            break
    return picked


def _loan_order(cands: list[Candidate]) -> list[Candidate]:
    return sorted(cands, key=lambda c: (-c.loan_count, c.ranking))


def _preference(c: Candidate) -> tuple[int, int]:
    return (0 if _is_first_vol(c.vol) else 1, -c.loan_count)


def _is_first_vol(vol: str | None) -> bool:
    return vol is None or _FIRST_VOL.fullmatch(vol.replace(" ", "")) is not None


def _series_key(c: Candidate) -> tuple[str, str]:
    return (_normalize(c.title), _normalize(c.authors))


def _normalize(s: str) -> str:
    """NFKC, 소문자, 공백·문장부호 제거. 실제 데이터를 보고 규칙을 보완한다."""
    return _NON_WORD.sub("", unicodedata.normalize("NFKC", s).lower())


def _text(v: object) -> str | None:
    if v is None:
        return None
    s = str(v).strip()
    return s or None


def _to_int(v: object) -> int | None:
    s = _text(v)
    if s is None:
        return None
    try:
        return int(s.replace(",", ""))
    except ValueError:
        return None
