"""이슈 #5 평가 결과 채점 및 리포트 스크립트.

사용법:
  uv run python tests/eval/score.py tests/eval/results/latest.json
  uv run python tests/eval/score.py tests/eval/results/latest.json --interactive
  uv run python tests/eval/score.py tests/eval/results/latest.json --report report.md
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from app.modules.web.recommendations.schemas import Book

_REPO_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_BOOKS = Path(__file__).resolve().parent / "fixtures" / "books.json"
_AGE_LABELS = {"8": "초등", "14": "청소년"}


def age_label(age_group: str) -> str:
    """정보나루 연령 코드를 리포트용 표기로 바꾼다(8 → 초등, 14 → 청소년, 20 → 20대)."""
    return _AGE_LABELS.get(age_group, f"{age_group}대")


def _ensure_repo_root() -> None:
    if str(_REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(_REPO_ROOT))


def _percentile(sorted_values: list[int], ratio: float) -> float:
    if not sorted_values:
        return 0.0
    index = round((len(sorted_values) - 1) * ratio)
    return float(sorted_values[index])


def summarize_results(
    payload: dict[str, Any],
    books_by_isbn: dict[str, Book] | None = None,
) -> dict[str, Any]:
    """평가 결과 JSON에서 이유 품질·지연시간·순위 적합도 지표를 계산한다."""
    verify_fn = None
    if books_by_isbn is not None:
        _ensure_repo_root()
        from app.modules.web.recommendations.explain import verify_reason

        verify_fn = verify_reason

    cases = payload.get("cases", [])
    latencies = sorted(int(case["latency_ms"]) for case in cases)

    total_picks = 0
    llm_count = 0
    template_count = 0
    ungrounded_count = 0
    underfill_count = 0
    hit_at_3_hits = 0
    hit_at_3_total = 0
    relevance_counts = {"0": 0, "1": 0, "2": 0}
    relevance_scores: list[int] = []

    for case in cases:
        concern = case["concern"]
        picks = case.get("picks", [])
        if len(picks) < 3:
            underfill_count += 1

        expected_isbns = set(case.get("expected_isbns") or [])
        if expected_isbns:
            hit_at_3_total += 1
            if any(pick.get("isbn13") in expected_isbns for pick in picks[:3]):
                hit_at_3_hits += 1

        for pick in picks:
            total_picks += 1
            reason_type = pick.get("reason_type")
            if reason_type == "llm":
                llm_count += 1
                is_grounded = bool(pick.get("grounded", True))
                if verify_fn is not None and books_by_isbn is not None:
                    book = books_by_isbn.get(pick["isbn13"])
                    if book is not None:
                        is_grounded = verify_fn(pick["reason"], concern, book)
                if not is_grounded:
                    ungrounded_count += 1
            else:
                template_count += 1

            rel = pick.get("relevance_score")
            if isinstance(rel, int) and rel in (0, 1, 2):
                relevance_scores.append(rel)
                relevance_counts[str(rel)] += 1

    latency_avg = round(sum(latencies) / len(latencies), 1) if latencies else 0.0
    template_rate = round(template_count / total_picks, 4) if total_picks else 0.0
    llm_reason_coverage = round(llm_count / total_picks, 4) if total_picks else 0.0
    underfill_rate = round(underfill_count / len(cases), 4) if cases else 0.0
    hit_at_3 = round(hit_at_3_hits / hit_at_3_total, 4) if hit_at_3_total else None
    relevance_avg = (
        round(sum(relevance_scores) / len(relevance_scores), 3) if relevance_scores else None
    )

    return {
        "total_cases": len(cases),
        "total_picks": total_picks,
        "hit_at_3": hit_at_3,
        "hit_at_3_hits": hit_at_3_hits,
        "hit_at_3_total": hit_at_3_total,
        "llm_count": llm_count,
        "template_count": template_count,
        "template_rate": template_rate,
        "llm_reason_coverage": llm_reason_coverage,
        "underfill_count": underfill_count,
        "underfill_rate": underfill_rate,
        "ungrounded_count": ungrounded_count,
        "latency_avg_ms": latency_avg,
        "latency_p50_ms": _percentile(latencies, 0.50),
        "latency_p95_ms": _percentile(latencies, 0.95),
        "rated_picks_count": len(relevance_scores),
        "relevance_avg": relevance_avg,
        "relevance_counts": relevance_counts,
    }


def interactive_score(payload: dict[str, Any]) -> dict[str, Any]:
    """대화형으로 상위 3권의 순위 적합도(0=부적합, 1=보통, 2=적합)를 입력받는다."""
    for case in payload.get("cases", []):
        print(
            f"\n[{case['id']}] ({age_label(case['age_group'])} / KDC {case['kdc']} / "
            f"{case['page_range']})"
        )
        print(f"고민: {case['concern']}")
        for idx, pick in enumerate(case.get("picks", []), start=1):
            if pick.get("relevance_score") in (0, 1, 2):
                continue
            print(
                f"  {idx}. {pick['title']} ({pick['author']}, {pick.get('pages')}쪽, "
                f"score={pick.get('score')}) [{pick['reason_type']}]"
            )
            print(f"     이유: {pick['reason']}")
            while True:
                raw = input("     적합도 (0=부적합, 1=보통, 2=적합, Enter=건너뛰기): ").strip()
                if raw == "":
                    break
                if raw in {"0", "1", "2"}:
                    pick["relevance_score"] = int(raw)
                    break
                print("     0, 1, 2 중 하나를 입력하세요.")
    return payload


def format_markdown_report(payload: dict[str, Any], summary: dict[str, Any]) -> str:
    """요약 지표와 케이스별 결과를 Markdown 리포트로 정리한다."""
    meta = payload.get("metadata", {})
    hit_at_3 = summary.get("hit_at_3")
    hit_at_3_str = (
        f"{hit_at_3 * 100:.1f}% ({summary['hit_at_3_hits']}/{summary['hit_at_3_total']})"
        if hit_at_3 is not None
        else "-"
    )
    lines = [
        "# 추천 평가 세트 실행 결과",
        "",
        f"- 실행 시각: {meta.get('generated_at', '-')}",
        f"- 실행 모드: {meta.get('mode', '-')}",
        f"- 임베딩 모델: `{meta.get('embedding_model', '-')}`",
        f"- LLM 모델: `{meta.get('llm_model', '-')}`",
        "",
        "## 요약 지표",
        "",
        "| 지표 | 값 |",
        "| --- | --- |",
        f"| 평가 케이스 수 | {summary['total_cases']} |",
        f"| 추천 도서 수 | {summary['total_picks']} |",
        f"| Hit@3 (정답 ISBN 포함률) | {hit_at_3_str} |",
        f"| LLM Reason Coverage | {summary['llm_reason_coverage'] * 100:.1f}% "
        f"({summary['llm_count']}/{summary['total_picks']}, "
        f"템플릿 {summary['template_count']}건) |",
        f"| Underfill Rate (<3권) | {summary['underfill_rate'] * 100:.1f}% "
        f"({summary['underfill_count']} / {summary['total_cases']}) |",
        f"| 근거 외 내용(이유 검사 실패) 건수 | {summary['ungrounded_count']} |",
        f"| 지연시간 avg / p50 / p95 (ms) | {summary['latency_avg_ms']} / "
        f"{summary['latency_p50_ms']:.0f} / {summary['latency_p95_ms']:.0f} |",
        f"| 순위 적합도 채점 (0/1/2) | {summary['rated_picks_count']}건 "
        f"(평균 {summary['relevance_avg'] if summary['relevance_avg'] is not None else '-'}) |",
        "",
        "## 케이스별 결과",
        "",
    ]

    for case in payload.get("cases", []):
        lines.append(
            f"### {case['id']} ({age_label(case['age_group'])}, KDC {','.join(case['kdc'])}, "
            f"{case['page_range']}, {case['latency_ms']}ms)"
        )
        lines.append(f"- 고민: {case['concern']}")
        for idx, pick in enumerate(case.get("picks", []), start=1):
            rel = pick.get("relevance_score")
            rel_str = f", 적합도={rel}" if rel is not None else ""
            lines.append(
                f"  {idx}. **{pick['title']}** (유사도={pick.get('score')}, "
                f"{pick['reason_type']}, grounded={pick.get('grounded')}{rel_str}) — "
                f"{pick['reason']}"
            )
        lines.append("")

    return "\n".join(lines)


def _load_books_map(books_path: Path) -> dict[str, Book] | None:
    if not books_path.exists():
        return None
    _ensure_repo_root()
    from app.modules.web.recommendations.schemas import Book

    raw = json.loads(books_path.read_text(encoding="utf-8"))
    return {item["isbn13"]: Book.model_validate(item) for item in raw}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="이슈 #5 평가 결과 채점기")
    parser.add_argument("result_path", type=Path)
    parser.add_argument("--books", type=Path, default=_DEFAULT_BOOKS)
    parser.add_argument("--interactive", action="store_true", help="순위 적합도 3단계 수동 채점")
    parser.add_argument("--report", type=Path, default=None, help="Markdown 리포트 저장 경로")
    args = parser.parse_args(argv)

    payload = json.loads(args.result_path.read_text(encoding="utf-8"))
    if args.interactive:
        payload = interactive_score(payload)
        args.result_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    books_map = _load_books_map(args.books)
    summary = summarize_results(payload, books_map)
    print(json.dumps(summary, ensure_ascii=False, indent=2))

    if args.report is not None:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(format_markdown_report(payload, summary), encoding="utf-8")
        print(f"Saved report to {args.report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
