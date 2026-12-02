"""AI 리뷰 결과(JSON)를 PR Review 페이로드·Walkthrough 코멘트로 변환한다.

usage: post_review.py <result.json> <marker> <title>
"""

import json
import re
import sys
from pathlib import Path


def _diff_path(header: str) -> str | None:
    """'+++ b/<path>' 헤더에서 경로를 꺼낸다. /dev/null이면 None.

    git은 공백이 든 경로 뒤에 탭을 붙이고, 비ASCII·특수문자 경로는 C 스타일로 인용한다
    (예: '+++ "b/\\355\\225\\234.py"').
    """
    raw = header[4:].rstrip("\t")
    if raw.startswith('"') and raw.endswith('"'):
        raw = raw[1:-1].encode().decode("unicode_escape").encode("latin-1").decode("utf-8")
    return raw[2:] if raw.startswith("b/") else None


def parse_valid_right_lines(diff_text: str) -> set[tuple[str, int]]:
    valid: set[tuple[str, int]] = set()
    current_path: str | None = None
    right_line: int | None = None
    hunk_re = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")

    for raw in diff_text.splitlines():
        if raw.startswith("diff --git "):
            # 새 파일 블록: 첫 hunk 전까지만 ---/+++를 헤더로 본다(본문의 "++" 라인 오인 방지)
            current_path, right_line = None, None
        elif right_line is None:
            if raw.startswith("+++ "):
                current_path = _diff_path(raw)
            elif raw.startswith("@@ ") and current_path is not None:
                m = hunk_re.match(raw)
                right_line = int(m.group(1)) if m else None
        elif raw.startswith("@@ "):
            m = hunk_re.match(raw)
            right_line = int(m.group(1)) if m else None
        elif raw.startswith(("+", " ")):
            valid.add((current_path, right_line))
            right_line += 1
    return valid


def main(argv: list[str]) -> None:
    result_path, marker, title = argv

    meta = json.loads(Path("/tmp/pr_meta.json").read_text())
    structured = json.loads(Path(result_path).read_text())
    diff_text = Path("/tmp/pr_diff.patch").read_text(errors="replace")
    valid_lines = parse_valid_right_lines(diff_text)

    walkthrough = (structured.get("walkthrough") or "").strip()
    review_summary = (structured.get("review_summary") or "").strip()
    raw_comments = structured.get("comments") or []

    inline_comments = []
    off_diff_comments = []
    all_comments_md = []

    for c in raw_comments:
        path = str(c.get("path", "")).removeprefix("./")
        line = c.get("line")
        sev = str(c.get("severity", "medium")).upper()
        body = str(c.get("body", "")).strip()
        if not path or not body:
            continue

        formatted = f"**[{sev}]** {body}"
        all_comments_md.append(f"- **[{sev}]** `{path}:{line}` — {body}")

        if isinstance(line, int) and (path, line) in valid_lines:
            inline_comments.append(
                {
                    "path": path,
                    "line": line,
                    "side": "RIGHT",
                    "body": formatted,
                }
            )
        else:
            off_diff_comments.append(f"- **[{sev}]** `{path}:{line}` — {body}")

    walkthrough_parts = [
        marker,
        "## 📋 PR 주요 변경사항 요약",
        "",
        walkthrough or "변경사항 요약을 생성하지 못했습니다.",
    ]
    Path("/tmp/walkthrough_comment.md").write_text("\n".join(walkthrough_parts))

    review_body_parts = [f"## {title}", "", review_summary]
    if off_diff_comments:
        review_body_parts.extend(
            [
                "",
                "### 추가 코멘트 (diff 외 위치)",
                *off_diff_comments,
            ]
        )

    payload = {
        "commit_id": meta["headRefOid"],
        "event": "COMMENT",
        "body": "\n".join(review_body_parts),
        "comments": inline_comments,
    }
    Path("/tmp/review_payload.json").write_text(json.dumps(payload, ensure_ascii=False))

    fallback_parts = [f"## {title}", "", review_summary]
    if all_comments_md:
        fallback_parts.extend(["", "### 상세 리뷰 코멘트", *all_comments_md])
    Path("/tmp/fallback_comment.md").write_text("\n".join(fallback_parts))


if __name__ == "__main__":
    main(sys.argv[1:4])
