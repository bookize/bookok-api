"""1단계 후보 조회 (BE-1)."""

import asyncio
import logging
import re
import unicodedata
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from app.core.errors import UpstreamUnavailable
from app.integrations.data4library import client as data4library

from .schemas import Candidate, CandidateResult

PAGE_SIZE = 60
_STUDY_AND_CHILDREN = ("5", "6", "7")  # 학습참고서(5·6)·아동(7)
_STUDY = ("5", "6")
# 연령 코드 → 뺄 부가기호 첫 자리. AgeGroup에 연령을 늘리면 여기에도 기준을 정한다(#15).
# 정보나루 연령은 빌린 회원의 연령이다. 성인도 아동 도서를 많이 빌려서(부모가 자기 카드로 대출)
# 청소년·20~60대는 아동(7)까지 빼고, 초등은 대출의 대부분이 아동 도서라 학습참고서만 뺀다.
EXCLUDED_ADDITION_PREFIXES_BY_AGE: dict[str, tuple[str, ...]] = {
    "8": _STUDY,
    "14": _STUDY_AND_CHILDREN,
    "20": _STUDY_AND_CHILDREN,
    "30": _STUDY_AND_CHILDREN,
    "40": _STUDY_AND_CHILDREN,
    "50": _STUDY_AND_CHILDREN,
    "60": _STUDY_AND_CHILDREN,
}
_FIRST_VOL = re.compile(r"제?0*1권?")
_NON_WORD = re.compile(r"[\W_]+")
KST = ZoneInfo("Asia/Seoul")
log = logging.getLogger(__name__)

# (연령, 분야) → (받은 날, 거르고 중복 제거한 대출순 목록). 그날 안에서만 쓴다.
# 정보나루 loanItemSrch가 최대 13초까지 걸려(docs/05-roles.md) 하루 단위로 캐시한다.
# 조합은 연령 7 × 분야 10 = 70개라 따로 비우지 않는다. 서버 메모리라 재시작하면 비워진다.
_cache: dict[tuple[str, str], tuple[date, list[Candidate]]] = {}
# 캐시가 빈 (연령, 분야)에 동시 요청이 몰리면 loanItemSrch를 한 번만 부르고 결과를 나눠 쓴다.
_inflight: dict[tuple[str, str], asyncio.Task[list[Candidate]]] = {}


def _today() -> date:
    """캐시 경계는 한국 날짜 기준(서버가 UTC여도 KST 자정에 바뀐다)."""
    return datetime.now(KST).date()


async def fetch_candidates(age: str, kdc: list[str], k: int = 30) -> CandidateResult:
    """연령·분야별 최근 1년 인기 대출에서 후보 k권을 고른다.

    - 분야마다 loanItemSrch 1회(최대 3회, pageSize=60)
    - 후보는 분야 수와 상관없이 총 k권. 분야당 k // len(kdc)권(나머지는 앞 분야부터 1권씩)을
      대출순으로 고르고, 거른 뒤 부족한 분야의 몫은 다른 분야의 다음 순위로 채운다
    - 연령별로 정한 부가기호 첫 자리(학습참고서 5·6, 초등이 아니면 아동 7까지)는 뺀다
    - (정규화한 서명, 저자)가 같으면 vol이 비었거나 1인 권, 그다음 대출이 많은 권만 남긴다
    - 대출 수가 같으면 isbn13 오름차순(응답 순서와 상관없이 결과가 같게)
    - 최종 3권은 rank가 분야와 상관없이 유사도로 고른다(분야별 몫 없음)
    - (연령, 분야)별 결과는 그날 하루 캐시한다
    - 일부 분야만 실패하면 남은 분야로 k권을 채우고 failed_kdc에 적는다.
      모든 분야가 실패하면 UpstreamUnavailable("data4library")
    """
    if not kdc or k <= 0:
        return CandidateResult(candidates=[])
    results = await asyncio.gather(
        *(_fetch_field(age, code) for code in kdc), return_exceptions=True
    )

    per_field: list[list[Candidate]] = []
    failed: list[str] = []
    for code, res in zip(kdc, results, strict=True):
        if isinstance(res, UpstreamUnavailable):
            failed.append(code)
        elif isinstance(res, BaseException):
            raise res  # 정보나루 장애가 아닌 예외(버그)는 그대로 올린다
        else:
            per_field.append(res)
    if not per_field:
        raise UpstreamUnavailable("data4library", "all fields failed")
    if failed:
        log.warning("loanItemSrch failed for some fields kdc=%s", failed)
    return CandidateResult(candidates=_allocate(per_field, k), failed_kdc=failed)


async def _fetch_field(age: str, code: str) -> list[Candidate]:
    """분야 하나의 거르고 중복 제거한 대출순 목록. 그날 받은 적이 있으면 캐시를 쓴다."""
    key = (age, code)
    today = _today()
    cached = _cache.get(key)
    if cached and cached[0] == today:
        return cached[1]
    task = _inflight.get(key)
    if task is None:
        task = asyncio.create_task(_load_field(age, code, today))
        _inflight[key] = task
        task.add_done_callback(lambda _: _inflight.pop(key, None))
    # 한 요청이 취소돼도 같은 호출을 기다리는 다른 요청은 계속 받게 shield
    return await asyncio.shield(task)


async def _load_field(age: str, code: str, today: date) -> list[Candidate]:
    body = await data4library.call(
        "loanItemSrch",
        {
            "age": age,
            "kdc": code,
            "startDt": (today - timedelta(days=365)).isoformat(),
            "pageSize": PAGE_SIZE,
        },
    )
    field = _dedupe_series(_filter(_parse_docs(body), age))
    _cache[(age, code)] = (today, field)
    return field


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


def _filter(cands: list[Candidate], age: str) -> list[Candidate]:
    """연령별로 정한 부가기호 첫 자리 제외. 부가기호가 빈 책은 남긴다."""
    excluded = EXCLUDED_ADDITION_PREFIXES_BY_AGE[age]
    return [c for c in cands if not (c.addition_symbol and c.addition_symbol.startswith(excluded))]


def _dedupe_series(cands: list[Candidate]) -> list[Candidate]:
    """(정규화한 서명, 저자)마다 한 권. 1권(또는 권차 없음) 우선, 다음은 대출 많은 권.

    결과는 대출순(loan_count 내림차순, 같으면 isbn13 오름차순).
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
    return sorted(cands, key=lambda c: (-c.loan_count, c.isbn13))


def _preference(c: Candidate) -> tuple[int, int, str]:
    return (0 if _is_first_vol(c.vol) else 1, -c.loan_count, c.isbn13)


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
