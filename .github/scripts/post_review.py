"""AI 리뷰 결과(JSON)를 PR Review 페이로드·Walkthrough 코멘트로 변환한다.

usage: post_review.py <result.json> <marker> <title>
"""

import json
import re
import sys
from pathlib import Path


def parse_valid_right_lines(diff_text: str) -> set[tuple[str, int]]:
    valid: set[tuple[str, int]] = set()
    current_path: str | None = None
    right_line: int | None = None
    hunk_re = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")

    for raw in diff_text.splitlines():
        if raw.startswith("+++ b/"):
            current_path = raw[6:]
            right_line = None
        elif raw.startswith("+++ /dev/null"):
            current_path = None
            right_line = None
        elif raw.startswith("@@ ") and current_path is not None:
            m = hunk_re.match(raw)
            right_line = int(m.group(1)) if m else None
        elif current_path is not None and right_line is not None:
            if raw.startswith("+") and not raw.startswith("+++"):
                valid.add((current_path, right_line))
                right_line += 1
            elif raw.startswith(" "):
                valid.add((current_path, right_line))
                right_line += 1
            elif raw.startswith("-") and not raw.startswith("---"):
                pass
    return valid


RESULT_PATH, MARKER, TITLE = sys.argv[1:4]

meta = json.loads(Path("/tmp/pr_meta.json").read_text())
result = json.loads(Path(RESULT_PATH).read_text())
diff_text = Path("/tmp/pr_diff.patch").read_text(errors="replace")
valid_lines = parse_valid_right_lines(diff_text)


def extract_structured(res: dict) -> dict:
    if "walkthrough" in res:
        return res
    if isinstance(res.get("structured_output"), dict):
        return res["structured_output"]
    for key in ("structured_output", "response", "result", "output", "text"):
        val = res.get(key)
        if isinstance(val, dict):
            return val
        if not isinstance(val, str) or not val.strip():
            continue
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", val.strip())
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            m = re.search(r"\{.*\}", text, re.S)
            if m:
                try:
                    return json.loads(m.group(0))
                except json.JSONDecodeError:
                    pass
        # 스키마를 따르지 않은 평문 응답은 요약으로 그대로 게시
        return {"walkthrough": "", "review_summary": val.strip(), "comments": []}
    return {}


structured = extract_structured(result)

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
    MARKER,
    "## 📋 PR 주요 변경사항 요약",
    "",
    walkthrough or "변경사항 요약을 생성하지 못했습니다.",
]
Path("/tmp/walkthrough_comment.md").write_text("\n".join(walkthrough_parts))

review_body_parts = [f"## {TITLE}", "", review_summary]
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

fallback_parts = [f"## {TITLE}", "", review_summary]
if all_comments_md:
    fallback_parts.extend(["", "### 상세 리뷰 코멘트", *all_comments_md])
Path("/tmp/fallback_comment.md").write_text("\n".join(fallback_parts))
