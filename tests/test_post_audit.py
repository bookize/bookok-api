import importlib.util
import json
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "post_audit", Path(__file__).parents[1] / ".github/scripts/post_audit.py"
)
assert _spec is not None
assert _spec.loader is not None
post_audit = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(post_audit)

COMMIT_META = {
    "sha": "abcdef1234567890",
    "short_sha": "abcdef1",
    "url": "https://github.com/o/r/commit/abcdef1234567890",
    "message": "feat: 추천 단계 추가 (#12)",
    "author": "dev",
    "files": ["app/features/recommendations/service.py"],
    "pr": {
        "number": 12,
        "title": "feat: 추천 단계 추가",
        "url": "https://github.com/o/r/pull/12",
    },
}


def test_main_filters_severities_and_builds_issues(tmp_path: Path) -> None:
    (tmp_path / "commit_meta.json").write_text(json.dumps(COMMIT_META))
    (tmp_path / "result.json").write_text(
        json.dumps(
            {
                "summary": "중대 결함 1건 포함",
                "overall_risk": "critical",
                "findings": [
                    {
                        "severity": "critical",
                        "category": "compliance",
                        "path": "./app/main.py",
                        "line": 10,
                        "title": "concern 로깅 금지 위반",
                        "body": "로그에 원문이 남습니다.",
                        "suggestion": "로그 필드를 제거하세요.",
                    },
                    {
                        "severity": "high",
                        "category": "bug",
                        "path": "app/service.py",
                        "line": "42",
                        "title": "예외 누락",
                        "body": "UpstreamUnavailable 미처리",
                        "suggestion": "try/except를 추가하세요.",
                    },
                    {
                        "severity": "medium",
                        "category": "test",
                        "path": "app/router.py",
                        "line": None,
                        "title": "테스트 보강 필요",
                        "body": "실패 케이스 검증이 없습니다.",
                        "suggestion": "pytest 케이스를 추가하세요.",
                    },
                    {
                        "severity": "low",
                        "category": "maintainability",
                        "path": "app/utils.py",
                        "line": 5,
                        "title": "변수명 개선",
                        "body": "더 명확한 이름이 좋습니다.",
                        "suggestion": "rename",
                    },
                ],
            }
        )
    )

    post_audit.main([str(tmp_path)])

    issues = json.loads((tmp_path / "issues_to_create.json").read_text())
    assert len(issues) == 3

    assert [i["severity"] for i in issues] == ["critical", "high", "medium"]
    assert issues[0]["title"] == "[Audit][CRITICAL] concern 로깅 금지 위반"
    assert issues[0]["labels"] == ["ai-audit", "severity:critical"]
    assert f"<!-- ai-audit-key:{issues[0]['dedup_key']} -->" in issues[0]["body"]
    assert "`app/main.py:10`" in issues[0]["body"]
    assert "[#12](https://github.com/o/r/pull/12)" in issues[0]["body"]

    assert issues[1]["labels"] == ["ai-audit", "severity:high"]
    assert "`app/service.py:42`" in issues[1]["body"]

    assert issues[2]["labels"] == ["ai-audit", "severity:medium"]
    assert "`app/router.py`" in issues[2]["body"]
    assert "`app/router.py:None`" not in issues[2]["body"]

    summary = (tmp_path / "audit_summary.md").read_text()
    assert "Critical 1건 · High 1건 · Medium 1건 · Low 1건" in summary
    assert "**이슈 생성 대상 (`critical | high | medium`):** 3건" in summary
    assert "변수명 개선" in summary


def test_main_without_findings_or_pr(tmp_path: Path) -> None:
    meta_without_pr = {**COMMIT_META, "pr": None}
    (tmp_path / "commit_meta.json").write_text(json.dumps(meta_without_pr))
    (tmp_path / "result.json").write_text(
        json.dumps({"summary": "특이사항 없음", "overall_risk": "low", "findings": []})
    )

    post_audit.main([str(tmp_path)])

    issues = json.loads((tmp_path / "issues_to_create.json").read_text())
    assert issues == []

    summary = (tmp_path / "audit_summary.md").read_text()
    assert "**이슈 생성 대상 (`critical | high | medium`):** 0건" in summary
    assert "참고 (Low" not in summary


def test_build_audit_outputs_renders_body_without_pr() -> None:
    meta_without_pr = {**COMMIT_META, "pr": None}
    issues, _ = post_audit.build_audit_outputs(
        meta_without_pr,
        {
            "summary": "점검",
            "overall_risk": "high",
            "findings": [
                {
                    "severity": "high",
                    "category": "bug",
                    "path": "app/a.py",
                    "line": 3,
                    "title": "버그",
                    "body": "설명",
                    "suggestion": "",
                }
            ],
        },
    )
    assert len(issues) == 1
    assert "연결된 PR" not in issues[0]["body"]
    assert "권장 수정안" not in issues[0]["body"]


def test_dedup_key_matches_across_commits_and_lines() -> None:
    finding = {
        "severity": "high",
        "category": "bug",
        "path": "app/a.py",
        "line": 10,
        "title": "예외 누락",
        "body": "설명",
        "suggestion": "수정",
    }
    issues_first, _ = post_audit.build_audit_outputs(
        {**COMMIT_META, "sha": "111111111111", "short_sha": "1111111"},
        {"summary": "s", "overall_risk": "high", "findings": [finding]},
    )
    issues_second, _ = post_audit.build_audit_outputs(
        {**COMMIT_META, "sha": "222222222222", "short_sha": "2222222"},
        {
            "summary": "s",
            "overall_risk": "high",
            "findings": [{**finding, "line": 48}],
        },
    )
    assert issues_first[0]["dedup_key"] == issues_second[0]["dedup_key"]


def test_deduplicates_within_single_run_and_handles_nulls_and_invalid_lines() -> None:
    issues, _ = post_audit.build_audit_outputs(
        COMMIT_META,
        {
            "summary": None,
            "overall_risk": None,
            "findings": [
                {
                    "severity": "high",
                    "category": "bug",
                    "path": "app/a.py",
                    "line": 0,
                    "title": "중복 제목",
                    "body": "첫 번째 설명",
                    "suggestion": None,
                },
                {
                    "severity": "high",
                    "category": "bug",
                    "path": "app/a.py",
                    "line": "²",
                    "title": "중복 제목",
                    "body": "두 번째 설명",
                    "suggestion": "수정안",
                },
                {
                    "severity": "medium",
                    "category": "bug",
                    "path": None,
                    "line": -5,
                    "title": "경로 없음",
                    "body": "무시되어야 함",
                    "suggestion": "",
                },
                {
                    "severity": "medium",
                    "category": "bug",
                    "path": "app/b.py",
                    "line": -1,
                    "title": "음수 라인",
                    "body": "파일 단위 위치로 표시",
                    "suggestion": None,
                },
            ],
        },
    )
    assert len(issues) == 2
    assert issues[0]["title"] == "[Audit][HIGH] 중복 제목"
    assert "`app/a.py`" in issues[0]["body"]
    assert "`app/a.py:0`" not in issues[0]["body"]
    assert "권장 수정안" not in issues[0]["body"]
    assert issues[1]["title"] == "[Audit][MEDIUM] 음수 라인"
    assert "`app/b.py`" in issues[1]["body"]
    assert "`app/b.py:-1`" not in issues[1]["body"]
