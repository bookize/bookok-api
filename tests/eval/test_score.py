"""평가 세트 데이터, 실행기(--dry-run), 채점기 검증 테스트."""

import asyncio
import json
from pathlib import Path
from typing import get_args

from app.modules.web.recommendations import books as rec_books
from app.modules.web.recommendations.schemas import AgeGroup, Book
from tests.eval import run_eval, score

_EVAL_DIR = Path(__file__).resolve().parent


def test_cases_cover_all_dimensions():
    cases = run_eval.load_cases(_EVAL_DIR / "cases.json")
    books = run_eval.load_books(_EVAL_DIR / "fixtures" / "books.json")
    books_by_isbn = {b.isbn13: b for b in books}

    assert 20 <= len(cases) <= 30
    assert len({case["id"] for case in cases}) == len(cases)

    ages = {case["age_group"] for case in cases}
    kdcs = {code for case in cases for code in case["kdc"]}
    page_ranges = {case["page_range"] for case in cases}

    assert ages == set(get_args(AgeGroup))
    assert kdcs == {str(i) for i in range(10)}
    assert page_ranges == {"0-200", "201-350", "351+", "any"}
    assert all(isinstance(case["concern"], str) and case["concern"].strip() for case in cases)

    for case in cases:
        expected = case.get("expected_isbns")
        assert isinstance(expected, list)
        filtered_isbns = {b.isbn13 for b in rec_books.filter_pages(books, case["page_range"])}
        for isbn in expected:
            assert isbn in books_by_isbn, f"{case['id']} unknown expected isbn: {isbn}"
            assert isbn in filtered_isbns, f"{case['id']} expected isbn violates page_range: {isbn}"


def test_fixture_books_match_book_schema():
    raw = json.loads((_EVAL_DIR / "fixtures" / "books.json").read_text(encoding="utf-8"))
    assert len(raw) == 30
    books = [Book.model_validate(item) for item in raw]
    assert len({b.isbn13 for b in books}) == 30
    assert any(b.intro is None for b in books)
    assert any(b.pages is None for b in books)
    assert any("<br" in (b.intro or "") or "&lt;" in (b.intro or "") for b in books)
    assert any(" 저" in b.author for b in books)
    assert all(b.cover_url.startswith("https://image.yes24.com/goods/") for b in books)


def test_dry_run_end_to_end_and_scoring(tmp_path):
    cases = run_eval.load_cases(_EVAL_DIR / "cases.json")
    books = run_eval.load_books(_EVAL_DIR / "fixtures" / "books.json")

    result = asyncio.run(run_eval.evaluate_cases(cases, books, dry_run=True))
    assert result["metadata"]["mode"] == "dry_run"
    assert result["metadata"]["case_count"] == len(cases)

    out_json = tmp_path / "eval.json"
    out_json.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    books_map = {b.isbn13: b for b in books}
    summary = score.summarize_results(result, books_by_isbn=books_map)
    assert summary["total_cases"] == len(cases)
    assert summary["total_picks"] == 3 * len(cases)
    assert summary["ungrounded_count"] == 0
    assert summary["llm_count"] == 3 * len(cases)
    assert summary["llm_reason_coverage"] == 1.0
    assert summary["underfill_count"] == 0
    assert summary["underfill_rate"] == 0.0
    assert summary["hit_at_3_total"] > 0
    assert summary["hit_at_3"] is not None
    assert 0.0 <= summary["hit_at_3"] <= 1.0

    for case in result["cases"]:
        allowed_isbns = {b.isbn13 for b in rec_books.filter_pages(books, case["page_range"])}
        for pick in case["picks"]:
            assert pick["isbn13"] in allowed_isbns, (
                f"{case['id']} filter violation: {pick['isbn13']}"
            )
            assert not any(
                marker in pick["reason"] for marker in ("<br", "<b>", "<p>", "&nbsp;", "&lt;")
            )

    report = score.format_markdown_report(result, summary)
    assert "추천 평가 세트 실행 결과" in report
    assert "Hit@3" in report
    assert "LLM Reason Coverage" in report
    assert "Underfill Rate" in report


def test_summarize_results_detects_ungrounded_and_aggregates_relevance():
    books = run_eval.load_books(_EVAL_DIR / "fixtures" / "books.json")
    books_map = {b.isbn13: b for b in books}
    sample_book = books[0]

    payload = {
        "metadata": {"generated_at": "2026-12-01", "mode": "live"},
        "cases": [
            {
                "id": "c1",
                "age_group": "20",
                "kdc": ["1"],
                "page_range": "0-200",
                "concern": "직장 인간관계 고민",
                "latency_ms": 120,
                "picks": [
                    {
                        "isbn13": sample_book.isbn13,
                        "title": sample_book.title,
                        "author": sample_book.author,
                        "pages": sample_book.pages,
                        "score": 0.88,
                        "reason": "하버드대학교 연구에서 100만 부가 팔린 책입니다.",
                        "reason_type": "llm",
                        "grounded": True,
                        "relevance_score": 2,
                    },
                    {
                        "isbn13": sample_book.isbn13,
                        "title": sample_book.title,
                        "author": sample_book.author,
                        "pages": sample_book.pages,
                        "score": 0.72,
                        "reason": "선택한 조건에 맞는 인기 대출 도서입니다.",
                        "reason_type": "template",
                        "grounded": True,
                        "relevance_score": 1,
                    },
                ],
            }
        ],
    }

    summary = score.summarize_results(payload, books_by_isbn=books_map)
    assert summary["ungrounded_count"] == 1
    assert summary["llm_count"] == 1
    assert summary["template_count"] == 1
    assert summary["rated_picks_count"] == 2
    assert summary["relevance_avg"] == 1.5
    assert summary["relevance_counts"] == {"0": 0, "1": 1, "2": 1}


def test_age_label_names_child_and_teen_groups():
    assert score.age_label("8") == "초등"
    assert score.age_label("14") == "청소년"
    assert score.age_label("30") == "30대"


def test_summarize_results_computes_hit_at_3_and_underfill():
    payload = {
        "metadata": {"generated_at": "2026-12-10", "mode": "dry_run"},
        "cases": [
            {
                "id": "c-hit",
                "age_group": "30",
                "kdc": ["1"],
                "page_range": "201-350",
                "concern": "집중력 고민",
                "expected_isbns": ["9791100001005"],
                "latency_ms": 100,
                "picks": [
                    {"isbn13": "9791100001001", "reason": "ok", "reason_type": "llm"},
                    {"isbn13": "9791100001005", "reason": "ok", "reason_type": "llm"},
                    {"isbn13": "9791100001002", "reason": "ok", "reason_type": "template"},
                ],
            },
            {
                "id": "c-miss-underfill",
                "age_group": "30",
                "kdc": ["1"],
                "page_range": "0-200",
                "concern": "불안 고민",
                "expected_isbns": ["9791100001002"],
                "latency_ms": 200,
                "picks": [
                    {"isbn13": "9791100001001", "reason": "ok", "reason_type": "llm"},
                ],
            },
            {
                "id": "c-no-expected",
                "age_group": "8",
                "kdc": ["8"],
                "page_range": "0-200",
                "concern": "친구 고민",
                "expected_isbns": [],
                "latency_ms": 150,
                "picks": [
                    {"isbn13": "9791100001001", "reason": "ok", "reason_type": "llm"},
                    {"isbn13": "9791100001002", "reason": "ok", "reason_type": "llm"},
                    {"isbn13": "9791100001003", "reason": "ok", "reason_type": "llm"},
                ],
            },
        ],
    }

    summary = score.summarize_results(payload)
    assert summary["hit_at_3"] == 0.5
    assert summary["hit_at_3_hits"] == 1
    assert summary["hit_at_3_total"] == 2
    assert summary["underfill_count"] == 1
    assert summary["underfill_rate"] == round(1 / 3, 4)
    assert summary["llm_reason_coverage"] == round(6 / 7, 4)
