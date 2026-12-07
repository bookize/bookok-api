import importlib.util
import json
from pathlib import Path

import pytest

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
    diff = "diff --git a/x b/x\n+++ b/x\n@@ -0,0 +1,3 @@\n+a\x0cb\n+c\u2028d\r\n+e\rf\n"
    assert post_review.parse_valid_right_lines(diff) == {("x", 1), ("x", 2), ("x", 3)}


META = {
    "number": 7,
    "title": "ci: 리뷰",
    "url": "https://github.com/o/r/pull/7",
    "state": "OPEN",
    "author": {"login": "dev"},
    "headRefName": "ci/Agy-Review",
    "baseRefName": "main",
    "headRefOid": "abc123",
    "commits": [{"oid": "1234567890", "messageHeadline": "h", "messageBody": ""}],
}


def test_main_builds_review_files(tmp_path: Path) -> None:
    (tmp_path / "pr_meta.json").write_text(json.dumps(META))
    (tmp_path / "pr_diff.patch").write_text(DIFF)
    (tmp_path / "result.json").write_text(
        json.dumps(
            {
                "walkthrough": "W",
                "review_summary": "R",
                "summary": 'S "quoted"\n---',
                "verdict": "Request Changes",
                "score": 60,
                "risk": "high",
                "comments": [
                    {
                        "path": "./a.c",
                        "line": 2,
                        "severity": "blocker",
                        "title": "T",
                        "body": "inline",
                        "suggestion": "fix it",
                    },
                    {"path": "a.c", "line": 99, "severity": "low", "body": "off-diff"},
                    {"path": "b/a.c", "line": 3, "severity": "low", "body": "prefixed"},
                    {"path": "a.c", "line": "1", "severity": "low", "body": "str line"},
                    {"path": "b.py", "line": None, "severity": "low", "body": "no line"},
                ],
            }
        )
    )

    post_review.main([str(tmp_path), "<!-- m -->", "Opus"])

    payload = json.loads((tmp_path / "review_payload.json").read_text())
    assert payload["commit_id"] == "abc123"
    assert payload["comments"][0] == {
        "path": "a.c",
        "line": 2,
        "side": "RIGHT",
        "body": "**[BLOCKER] T**\n\ninline\n\n**개선안:** fix it",
    }
    assert payload["comments"][1]["path"] == "a.c"  # diff 헤더의 b/ 접두사 제거
    assert payload["comments"][2]["line"] == 1  # 문자열 line "1"도 인라인으로
    assert "- **[LOW]** `a.c:99` — off-diff" in payload["body"]
    assert "- **[LOW]** `b.py` — no line" in payload["body"]  # path:None 아님
    assert (tmp_path / "walkthrough_comment.md").read_text().startswith("<!-- m -->\n")
    assert "`a.c:2` — T — inline (개선안: fix it)" in (tmp_path / "fallback_comment.md").read_text()

    assert (tmp_path / "page_slug").read_text() == "pr-007-ci-agy-review"
    page = (tmp_path / "review_page.md").read_text()
    _, front_raw, body = page.split("---\n", 2)  # summary 안의 '---'는 JSON 문자열로 이스케이프됨
    front = json.loads(front_raw)
    assert front["status"] == "changes-requested"
    assert front["pr"]["repo"] == "o/r"
    assert front["review"]["findings"][0] == {
        "id": "R1",
        "severity": "high",
        "title": "[BLOCKER] T",
        "location": "a.c:2",
        "detail": "inline",
        "fix": "fix it",
    }
    assert front["review"]["commits"] == [{"sha": "1234567", "title": "h", "desc": ""}]
    assert front["metrics"][1]["tone"] == "danger"
    assert "## 주요 변경사항\n\nW" in body


@pytest.mark.parametrize(
    ("verdict", "status"),
    [
        ("Approve", "approved"),
        ("Approve with Suggestions", "open"),
        ("Request Changes", "changes-requested"),
    ],
)
def test_page_status_mapping(verdict: str, status: str) -> None:
    _, page = post_review.build_page(META, {"verdict": verdict}, [], "x")
    front = json.loads(page.split("---\n", 2)[1])
    assert front["status"] == status
    assert front["metrics"][0]["tone"] == "danger"  # score 없음 → 0점
