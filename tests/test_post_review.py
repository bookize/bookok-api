import importlib.util
import json
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "post_review", Path(__file__).parents[1] / ".github/scripts/post_review.py"
)
assert _spec is not None
assert _spec.loader is not None
post_review = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(post_review)

DIFF = """\
diff --git a/a.c b/a.c
--- a/a.c
+++ b/a.c
@@ -1,2 +1,3 @@
 int x;
+++counter;
-old
 y
diff --git a/gone.txt b/gone.txt
--- a/gone.txt
+++ /dev/null
@@ -1 +0,0 @@
-bye
diff --git a/my file.txt b/my file.txt
--- a/my file.txt\t
+++ b/my file.txt\t
@@ -0,0 +1 @@
+hi
diff --git "a/\\355\\225\\234.py" "b/\\355\\225\\234.py"
--- /dev/null
+++ "b/\\355\\225\\234.py"
@@ -0,0 +1 @@
+x = 1
"""

META = {"number": 7, "headRefOid": "abc1234def"}


def test_parse_valid_right_lines() -> None:
    assert post_review.parse_valid_right_lines(DIFF) == {
        ("a.c", 1),
        ("a.c", 2),  # 내용이 "++"로 시작하는 추가 라인
        ("a.c", 3),
        ("my file.txt", 1),  # 공백 경로 뒤 탭
        ("한.py", 1),  # git C 스타일 인용 경로
    }


def test_parse_only_splits_on_newline() -> None:
    # 폼피드·U+2028·단독 CR은 git에선 줄 구분자가 아니다
    diff = "diff --git a/x b/x\n+++ b/x\n@@ -0,0 +1,3 @@\n+a\x0cb\n+c d\r\n+e\rf\n"
    assert post_review.parse_valid_right_lines(diff) == {("x", 1), ("x", 2), ("x", 3)}


def _comment(**kw: object) -> dict:
    base = {
        "path": "a.c",
        "line": 2,
        "severity": "high",
        "key": "k",
        "title": "T",
        "intent": "I",
        "concern": "C",
        "suggestion": "S",
    }
    return base | kw


def _run(
    tmp_path: Path,
    result: dict,
    prior: list | None = None,
    diff: str = DIFF,
    scope: dict | None = None,
) -> int:
    (tmp_path / "pr_meta.json").write_text(json.dumps(META))
    (tmp_path / "pr_diff.patch").write_text(diff)
    (tmp_path / "result.json").write_text(json.dumps({"change_summary": "WHY", **result}))
    if prior is not None:
        (tmp_path / "prior_threads.json").write_text(json.dumps(prior))
    if scope is not None:
        (tmp_path / "review_scope.json").write_text(json.dumps(scope))
    return post_review.main([str(tmp_path), "<!-- m -->"])


def _payload(tmp_path: Path) -> dict:
    return json.loads((tmp_path / "review_payload.json").read_text())


def test_inline_body_focuses_on_intent_and_carries_key(tmp_path: Path) -> None:
    assert _run(tmp_path, {"comments": [_comment(path="./a.c")]}) == 0

    payload = _payload(tmp_path)
    assert payload["commit_id"] == "abc1234def"
    assert payload["comments"] == [
        {
            "path": "a.c",
            "line": 2,
            "side": "RIGHT",
            "body": "**[HIGH] T**\n\n**의도와 맥락**\nI\n\n**문제**\nC\n\n**제안**\nS\n\n"
            "<!-- ai-review-key:k -->",
        }
    ]
    summary = (tmp_path / "summary_comment.md").read_text()
    assert summary.startswith("<!-- m -->\n## 📋 변경사항 요약\n\nWHY\n")
    assert "`abc1234`" in summary
    assert "판정: **Request Changes**" in summary
    assert "리뷰 범위: PR 전체" in summary
    assert summary.rstrip().endswith("<!-- ai-review-sha:abc1234def -->")
    assert (tmp_path / "open_threads").read_text() == "1"


def test_low_is_dropped_and_unknown_severity_blocks(tmp_path: Path) -> None:
    result = {
        "comments": [
            _comment(key="low", severity="low"),
            _comment(key="odd", severity="blocker"),
        ],
    }
    assert _run(tmp_path, result) == 0

    comments = _payload(tmp_path)["comments"]
    assert len(comments) == 1
    assert comments[0]["body"].startswith("**[MEDIUM] T**")
    assert "LOW" not in _payload(tmp_path)["body"]


def test_off_diff_findings_are_anchored_inside_diff(tmp_path: Path) -> None:
    result = {
        "comments": [
            _comment(key="same-file", line=99),
            _comment(key="prefixed", path="b/a.c", line="3"),
            _comment(key="other-file", path="b.py", line=5),
        ],
    }
    assert _run(tmp_path, result) == 0

    comments = _payload(tmp_path)["comments"]
    assert [(c["path"], c["line"]) for c in comments] == [
        ("a.c", 3),  # 같은 파일의 가장 가까운 라인
        ("a.c", 3),  # b/ 접두사·문자열 라인 정규화, 옮기지 않음
        ("a.c", 1),  # PR에 없는 파일은 첫 변경 라인
    ]
    assert "`a.c:99`" in comments[0]["body"]
    assert "📍" not in comments[1]["body"]
    assert "`b.py:5`" in comments[2]["body"]


def test_unplaceable_finding_fails(tmp_path: Path) -> None:
    only_deletion = "diff --git a/g b/g\n--- a/g\n+++ /dev/null\n@@ -1 +0,0 @@\n-bye\n"
    assert _run(tmp_path, {"comments": [_comment()]}, diff=only_deletion) == 2


def test_prior_keys_are_not_reposted(tmp_path: Path) -> None:
    prior = [
        {"id": "T1", "key": "open-dup", "isResolved": False},
        {"id": "T2", "key": "done-before", "isResolved": True},
        {"id": "T3", "key": "still-open", "isResolved": False},
    ]
    result = {
        "comments": [
            _comment(key="open-dup"),
            _comment(key="done-before"),
            _comment(key="new"),
            _comment(key="new"),
        ],
    }
    scope = {"mode": "incremental", "base": "0123456789"}
    assert _run(tmp_path, result, prior, scope=scope) == 0

    comments = _payload(tmp_path)["comments"]
    assert [post_review.extract_key(c["body"]) for c in comments] == ["new"]
    assert not (tmp_path / "resolve_threads.json").exists()  # 리뷰는 스레드를 해결하지 않는다
    summary = (tmp_path / "summary_comment.md").read_text()
    assert "같은 지적 3건" in summary
    assert "아직 해결되지 않은 이전 스레드: 2건" in summary
    assert "리뷰 범위: 증분 (`0123456..abc1234`)" in summary
    assert (tmp_path / "open_threads").read_text() == "3"


def test_approve_when_nothing_remains(tmp_path: Path) -> None:
    prior = [{"id": "T1", "key": "old", "isResolved": True}]
    assert _run(tmp_path, {"comments": []}, prior) == 0

    assert _payload(tmp_path)["comments"] == []
    assert "판정: **Approve**" in (tmp_path / "summary_comment.md").read_text()
    assert (tmp_path / "open_threads").read_text() == "0"


def test_normalize_key() -> None:
    assert post_review.normalize_key(" Service Fallback!! ", "p", "t") == "service-fallback"
    auto = post_review.normalize_key("", "p", "t")
    assert auto.startswith("auto-")
    assert auto == post_review.normalize_key(None, "p", "t")


def test_summary_includes_cross_verification_stats_when_present(tmp_path: Path) -> None:
    (tmp_path / "verify_stats.json").write_text(
        json.dumps({"candidates": 3, "kept": 1, "dropped_fp": 2}), encoding="utf-8"
    )
    assert _run(tmp_path, {"comments": [_comment(key="kept-one")]}) == 0
    summary = (tmp_path / "summary_comment.md").read_text(encoding="utf-8")
    assert "- 교차 검증: 후보 3건 중 1건 통과 (오탐 2건 제외)" in summary


def test_all_candidates_dropped_as_false_positives_approves(tmp_path: Path) -> None:
    (tmp_path / "verify_stats.json").write_text(
        json.dumps({"candidates": 2, "kept": 0, "dropped_fp": 2}), encoding="utf-8"
    )
    assert _run(tmp_path, {"comments": []}) == 0
    summary = (tmp_path / "summary_comment.md").read_text(encoding="utf-8")
    assert "판정: **Approve**" in summary
    assert "- 교차 검증: 후보 2건 중 0건 통과 (오탐 2건 제외)" in summary
    assert (tmp_path / "open_threads").read_text(encoding="utf-8") == "0"
    assert _payload(tmp_path)["comments"] == []


def test_summary_includes_model_only_when_specified(tmp_path: Path) -> None:
    (tmp_path / "pr_meta.json").write_text(json.dumps(META), encoding="utf-8")
    (tmp_path / "pr_diff.patch").write_text(DIFF, encoding="utf-8")
    (tmp_path / "result.json").write_text(
        json.dumps({"change_summary": "WHY", "comments": []}), encoding="utf-8"
    )

    assert post_review.main([str(tmp_path), "<!-- m -->"]) == 0
    assert "- 모델:" not in (tmp_path / "summary_comment.md").read_text(encoding="utf-8")

    assert post_review.main([str(tmp_path), "<!-- m -->", "--model", "claude-opus-5-6"]) == 0
    assert "- 모델: `claude-opus-5-6`" in (tmp_path / "summary_comment.md").read_text(
        encoding="utf-8"
    )


def test_carry_forward_updates_sha_and_preserves_open_threads(tmp_path: Path) -> None:
    new_sha = "1234567890abcdef1234567890abcdef12345678"
    old_sha = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    (tmp_path / "pr_meta.json").write_text(
        json.dumps({"number": 7, "headRefOid": new_sha}), encoding="utf-8"
    )
    (tmp_path / "prior_threads.json").write_text(
        json.dumps(
            [
                {"id": "T1", "key": "open-1", "isResolved": False},
                {"id": "T2", "key": "done-1", "isResolved": True},
                {"id": "T3", "key": "open-2", "isResolved": False},
            ]
        ),
        encoding="utf-8",
    )
    prev = tmp_path / "prev_summary.md"
    prev.write_text(
        "<!-- m -->\n## 📋 변경사항 요약\n\n기존 의도 요약\n\n"
        f"### 🤖 AI 리뷰 결과 (`{old_sha[:7]}`)\n\n"
        "- 판정: **Request Changes**\n\n"
        f"<!-- ai-review-sha:{old_sha} -->\n",
        encoding="utf-8",
    )

    assert post_review.main([str(tmp_path), "<!-- m -->", "--carry-forward", str(prev)]) == 0

    summary = (tmp_path / "summary_comment.md").read_text(encoding="utf-8")
    assert summary.count("<!-- m -->") == 1
    assert "기존 의도 요약" in summary
    assert f"### 🤖 AI 리뷰 결과 (`{new_sha[:7]}`)" in summary
    assert summary.rstrip().endswith(f"<!-- ai-review-sha:{new_sha} -->")
    assert old_sha not in summary
    assert _payload(tmp_path) == {
        "commit_id": new_sha,
        "event": "COMMENT",
        "body": "",
        "comments": [],
    }
    assert (tmp_path / "open_threads").read_text(encoding="utf-8") == "2"


def test_carry_forward_appends_sha_marker_when_missing() -> None:
    new_sha = "deadbeef" * 5
    rendered = post_review.carry_forward_summary(
        "## 📋 변경사항 요약\n\n요약 본문", "<!-- m -->", new_sha
    )
    assert rendered.startswith("<!-- m -->\n## 📋 변경사항 요약\n")
    assert rendered.rstrip().endswith(f"<!-- ai-review-sha:{new_sha} -->")
