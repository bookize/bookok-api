"""YES24 Open API 실측 스크립트 (북콕 BE-2, 구현 전 확인용)

무엇을 확인하나
  1. 인증: 키 없음 / 잘못된 키일 때 실제 응답
  2. 응답 구조: itemList로 ISBN 30개를 얻고, itemDetail detail=N/Y 필드 차이
  3. Book 필드 실값: pages 타입·결측, 소개·목차 결측·길이·HTML 포함 여부, link/addOnLink, cover
  4. 오류 응답: 없는 ISBN, 형식이 틀린 ISBN의 HTTP 상태·errorCode·Content-Type
  5. 응답 헤더: 한도·재시도·캐시 관련 헤더가 있는지
  6. 지연: 30권을 초당 8회로 부를 때 호출별 p50/p95와 전체 시간
  7. (--burst) 초당 한도를 넘겼을 때 429 본문과 Retry-After
  8. (--save-fixtures DIR) 테스트용 샘플 응답 저장

사용법 (키는 환경변수로만 넘긴다. 출력·리포트에 키는 남지 않는다)
  macOS/Linux : export YES24_KEY="발급받은 키"
  Windows     : $env:YES24_KEY="발급받은 키"     (PowerShell)
  uv run --with httpx python scripts/yes24_probe.py
  uv run --with httpx python scripts/yes24_probe.py --burst
  uv run --with httpx python scripts/yes24_probe.py --save-fixtures app/integrations/yes24/fixtures

호출 수: 기본 약 40회, --burst 15회 추가 (Basic 일 20,000회 중)
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import statistics
import sys
import time
from collections import Counter
from pathlib import Path

import httpx

BASE = os.environ.get("YES24_BASE_URL", "https://apis.yes24.com/v1").rstrip("/")
KEY = os.environ.get("YES24_KEY") or os.environ.get(
    "YES24_API_KEY", ""
)  # 레포 .env 이름은 YES24_KEY
SEARCH_QUERY = os.environ.get("YES24_PROBE_QUERY", "에세이")
NOT_FOUND_ISBN = "9788900000009"  # 13자리·체크섬은 맞지만 없을 가능성이 높은 ISBN
BAD_ISBN = "12345"
HTML_TAG = re.compile(r"<[^>]+>|&[a-z]+;")
HEADER_HINT = re.compile(r"rate|limit|retry|cache|x-", re.I)


class Limiter:
    """초당 rate회로 간격을 두는 단순 제한기 (호출 시작 시각을 1/rate초씩 띄움)."""

    def __init__(self, rate: float):
        self.interval = 1.0 / rate
        self.next_at = 0.0
        self.lock = asyncio.Lock()

    async def wait(self) -> None:
        async with self.lock:
            now = time.monotonic()
            start = max(now, self.next_at)
            self.next_at = start + self.interval
        await asyncio.sleep(max(0.0, start - time.monotonic()))


def body_of(resp: httpx.Response):
    try:
        return resp.json()
    except ValueError:
        return {"_non_json": resp.text[:200]}


def summarize(resp: httpx.Response) -> dict:
    body = body_of(resp)
    return {
        "status": resp.status_code,
        "content_type": resp.headers.get("content-type"),
        "success": body.get("success") if isinstance(body, dict) else None,
        "errorCode": body.get("errorCode") if isinstance(body, dict) else None,
        "message": body.get("message") if isinstance(body, dict) else None,
        "retry_after": resp.headers.get("retry-after"),
    }


def first_item(body) -> dict | None:
    try:
        items = body["data"]["items"]
    except (KeyError, TypeError):
        return None
    return items[0] if items else None


def pct(values: list[float], p: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, round(p / 100 * (len(ordered) - 1))))
    return round(ordered[idx], 3)


def describe_item(item: dict) -> dict:
    detail = item.get("contentDetail") or {}
    intro = detail.get("bookIntroduction")
    toc = detail.get("tableOfContents")
    summary = detail.get("bookSummary")
    return {
        "isbn13": item.get("isbn13"),
        "title": item.get("title"),
        "pages": item.get("pages"),
        "pages_type": type(item.get("pages")).__name__,
        "contentDetail_is_null": item.get("contentDetail") is None,
        "intro_len": len(intro) if intro else 0,
        "summary_len": len(summary) if summary else 0,
        "toc_len": len(toc) if toc else 0,
        "intro_has_html": bool(intro and HTML_TAG.search(intro)),
        "toc_has_html": bool(toc and HTML_TAG.search(toc)),
        "link": item.get("link"),
        "addOnLink": item.get("addOnLink"),
        "cover": item.get("cover"),
        "adultYn": item.get("adultYn"),
        "itemStatus": item.get("itemStatus"),
        "goodsType": item.get("goodsType"),
        "series": item.get("series"),
    }


async def main() -> int:
    ap = argparse.ArgumentParser(description="YES24 Open API 실측")
    ap.add_argument("--burst", action="store_true", help="초당 한도 초과(429) 확인, 15회 추가 호출")
    ap.add_argument("--save-fixtures", metavar="DIR", help="샘플 응답을 DIR에 JSON으로 저장")
    ap.add_argument("--rate", type=float, default=8.0, help="지연 측정 시 초당 호출 수 (기본 8)")
    args = ap.parse_args()

    if not KEY:
        print("YES24_KEY 환경변수가 없습니다(.env 값을 export 하세요).", file=sys.stderr)
        return 2

    report: dict = {"base": BASE, "checked_at": time.strftime("%Y-%m-%d %H:%M:%S")}
    raw: dict[str, object] = {}
    headers = {"X-Api-Key": KEY}
    detail_url = f"{BASE}/goods/itemDetail"

    async with httpx.AsyncClient(timeout=10.0) as client:
        # 1. 인증
        r = await client.get(detail_url, params={"searchType": "ISBN13", "query": NOT_FOUND_ISBN})
        report["auth_missing_key"] = summarize(r)
        r = await client.get(
            detail_url,
            headers={"X-Api-Key": "invalid-key"},
            params={"searchType": "ISBN13", "query": NOT_FOUND_ISBN},
        )
        report["auth_invalid_key"] = summarize(r)

        # 2. 검색으로 ISBN 30개 확보
        r = await client.get(
            f"{BASE}/goods/itemList",
            headers=headers,
            params={"query": SEARCH_QUERY, "category": "BOOK", "pageSize": 30},
        )
        body = body_of(r)
        raw["item_list"] = body
        items = (body.get("data") or {}).get("items") or [] if isinstance(body, dict) else []
        isbns = [i["isbn13"] for i in items if i.get("isbn13")]
        report["search"] = {
            **summarize(r),
            "query": SEARCH_QUERY,
            "items": len(items),
            "with_isbn13": len(isbns),
            "totalCount": (body.get("data") or {}).get("totalCount")
            if isinstance(body, dict)
            else None,
        }
        if not isbns:
            print(json.dumps(report, ensure_ascii=False, indent=2))
            print("검색 결과에서 ISBN을 얻지 못해 중단합니다.", file=sys.stderr)
            return 1

        # 3. detail=N vs Y
        compare = []
        for isbn in isbns[:3]:
            rn = await client.get(
                detail_url,
                headers=headers,
                params={"searchType": "ISBN13", "query": isbn, "detail": "N"},
            )
            ry = await client.get(
                detail_url,
                headers=headers,
                params={"searchType": "ISBN13", "query": isbn, "detail": "Y"},
            )
            n_item, y_item = first_item(body_of(rn)) or {}, first_item(body_of(ry)) or {}
            raw[f"detail_N_{isbn}"] = body_of(rn)
            compare.append(
                {
                    "isbn13": isbn,
                    "status_N": rn.status_code,
                    "status_Y": ry.status_code,
                    "only_in_Y": sorted(set(y_item) - set(n_item)),
                    "only_in_N": sorted(set(n_item) - set(y_item)),
                    "items_count_Y": len((body_of(ry).get("data") or {}).get("items") or [])
                    if isinstance(body_of(ry), dict)
                    else None,
                }
            )
            if ry.status_code == 200:
                report.setdefault(
                    "success_headers",
                    {k: v for k, v in ry.headers.items() if HEADER_HINT.search(k)},
                )
                report.setdefault("envelope_keys", sorted(body_of(ry).keys()))
                report.setdefault("data_keys", sorted((body_of(ry).get("data") or {}).keys()))
                report.setdefault("item_keys_Y", sorted(y_item.keys()))
        report["detail_compare"] = compare

        # 4. 오류 응답
        r = await client.get(
            detail_url,
            headers=headers,
            params={"searchType": "ISBN13", "query": NOT_FOUND_ISBN, "detail": "Y"},
        )
        report["error_not_found"] = summarize(r)
        raw["error_not_found"] = body_of(r)
        r = await client.get(
            detail_url,
            headers=headers,
            params={"searchType": "ISBN13", "query": BAD_ISBN, "detail": "Y"},
        )
        report["error_bad_isbn"] = summarize(r)
        raw["error_bad_isbn"] = body_of(r)

        # 5. 30권 지연·필드 통계 (설계의 2단계와 같은 모양: 병렬 + 초당 제한)
        limiter = Limiter(args.rate)
        latencies: list[float] = []
        statuses: Counter = Counter()
        described: list[dict] = []

        async def fetch(isbn: str):
            await limiter.wait()
            t0 = time.perf_counter()
            try:
                resp = await client.get(
                    detail_url,
                    headers=headers,
                    params={"searchType": "ISBN13", "query": isbn, "detail": "Y"},
                )
            except httpx.HTTPError as exc:
                statuses[f"exception:{type(exc).__name__}"] += 1
                return
            latencies.append(time.perf_counter() - t0)
            b = body_of(resp)
            statuses[
                f"{resp.status_code}:{b.get('errorCode') if isinstance(b, dict) else 'non_json'}"
            ] += 1
            item = first_item(b)
            if item:
                described.append(describe_item(item))
                raw[f"detail_Y_{isbn}"] = b

        await asyncio.sleep(1.5)  # 앞 단계 호출이 초당 한도 창에 섞이지 않게
        wall0 = time.perf_counter()
        await asyncio.gather(*(fetch(i) for i in isbns[:30]))
        wall = time.perf_counter() - wall0

        n = len(described) or 1
        report["batch_30"] = {
            "requested": len(isbns[:30]),
            "rate_per_sec": args.rate,
            "wall_seconds": round(wall, 2),
            "latency_p50": pct(latencies, 50),
            "latency_p95": pct(latencies, 95),
            "latency_max": round(max(latencies), 3) if latencies else None,
            "statuses": dict(statuses),
            "pages_null_rate": round(sum(d["pages"] is None for d in described) / n, 3),
            "pages_types": dict(Counter(d["pages_type"] for d in described)),
            "contentDetail_null_rate": round(
                sum(d["contentDetail_is_null"] for d in described) / n, 3
            ),
            "intro_empty_rate": round(sum(d["intro_len"] == 0 for d in described) / n, 3),
            "summary_empty_rate": round(sum(d["summary_len"] == 0 for d in described) / n, 3),
            "toc_empty_rate": round(sum(d["toc_len"] == 0 for d in described) / n, 3),
            "intro_len_median": statistics.median([d["intro_len"] for d in described])
            if described
            else None,
            "toc_len_median": statistics.median([d["toc_len"] for d in described])
            if described
            else None,
            "intro_html_rate": round(sum(d["intro_has_html"] for d in described) / n, 3),
            "toc_html_rate": round(sum(d["toc_has_html"] for d in described) / n, 3),
            "addOnLink_empty_rate": round(sum(not d["addOnLink"] for d in described) / n, 3),
            "adultYn": dict(Counter(d["adultYn"] for d in described)),
            "itemStatus": dict(Counter(str(d["itemStatus"]) for d in described)),
            "goodsType": dict(Counter(str(d["goodsType"]) for d in described)),
            "examples": [
                {k: d[k] for k in ("isbn13", "title", "pages", "link", "addOnLink", "cover")}
                for d in described[:3]
            ],
        }

        # 6. 초당 한도 초과 확인 (선택)
        if args.burst:
            burst_isbn = isbns[0]
            await asyncio.sleep(1.5)
            resps = await asyncio.gather(
                *(
                    client.get(
                        detail_url,
                        headers=headers,
                        params={"searchType": "ISBN13", "query": burst_isbn, "detail": "N"},
                    )
                    for _ in range(15)
                ),
                return_exceptions=True,
            )
            summary: Counter = Counter()
            first_429 = None
            for resp in resps:
                if isinstance(resp, Exception):
                    summary[f"exception:{type(resp).__name__}"] += 1
                    continue
                summary[str(resp.status_code)] += 1
                if resp.status_code == 429 and first_429 is None:
                    first_429 = {
                        **summarize(resp),
                        "headers": {k: v for k, v in resp.headers.items() if HEADER_HINT.search(k)},
                    }
                    raw["error_rate_limited"] = body_of(resp)
            report["burst_15"] = {"statuses": dict(summary), "first_429": first_429}

    out = Path("probe_report.json")
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print(f"\n리포트 저장: {out.resolve()}")

    if args.save_fixtures:
        d = Path(args.save_fixtures)
        d.mkdir(parents=True, exist_ok=True)
        saved = 0
        for name, b in raw.items():
            if name.startswith("detail_N_") or name == "item_list":
                continue
            (d / f"{name}.json").write_text(
                json.dumps(b, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            saved += 1
        print(f"fixtures {saved}개 저장: {d.resolve()}  (공개 레포에는 커밋하지 마세요)")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
