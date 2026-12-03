"""AI 리뷰 결과(JSON)를 PR Review 페이로드·Walkthrough 코멘트·Pages 리뷰 문서로 변환한다.

usage: post_review.py <context_dir> <marker> <title>
"""

import json
import re
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

VERDICT_STATUS = {"Approve": "approved", "Request Changes": "changes-requested"}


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

    # splitlines()는 \x0c·U+2028 등에서도 나눠 라인 번호가 밀리므로 \n으로만 나눈다
    for raw in diff_text.split("\n"):
        raw = raw.removesuffix("\r")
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
        elif raw.startswith(("+", " ")) and current_path is not None:
            valid.add((current_path, right_line))
            right_line += 1
    return valid


def main(argv: list[str]) -> None:
    """<ctx>의 pr_meta.json·pr_diff.patch·result.json을 읽어 같은 디렉터리에 게시용 파일을 쓴다."""
    ctx, marker, title = Path(argv[0]), argv[1], argv[2]

    meta = json.loads((ctx / "pr_meta.json").read_text(encoding="utf-8"))
    structured = json.loads((ctx / "result.json").read_text(encoding="utf-8"))
    valid_lines = parse_valid_right_lines(
        (ctx / "pr_diff.patch").read_bytes().decode("utf-8", errors="replace")
    )

    walkthrough = (structured.get("walkthrough") or "").strip()
    review_summary = (structured.get("review_summary") or "").strip()

    inline_comments = []
    off_diff_comments = []
    all_comments_md = []
    findings: list[tuple[str, str, str, str, str]] = []

    for c in structured.get("comments") or []:
        path = str(c.get("path", "")).strip().removeprefix("./")
        line = c.get("line")
        if isinstance(line, str) and line.strip().isdigit():  # 모델이 "12"처럼 문자열로 준 경우
            line = int(line)
        # 모델이 diff 헤더의 a/·b/ 접두사를 그대로 따라 쓴 경우
        if path.startswith(("a/", "b/")) and (path[2:], line) in valid_lines:
            path = path[2:]
        sev = str(c.get("severity", "medium")).upper()
        head = str(c.get("title", "")).strip()
        body = str(c.get("body", "")).strip()
        suggestion = str(c.get("suggestion", "")).strip()
        if not path or not body:
            continue

        loc = f"{path}:{line}" if isinstance(line, int) else path
        text = f"{head} — {body}" if head else body
        if suggestion:
            text += f" (개선안: {suggestion})"
        item = f"- **[{sev}]** `{loc}` — {text}"
        all_comments_md.append(item)
        findings.append((sev, head, loc, body, suggestion))

        if isinstance(line, int) and (path, line) in valid_lines:
            inline = f"**[{sev}] {head}**\n\n{body}" if head else f"**[{sev}]** {body}"
            if suggestion:
                inline += f"\n\n**개선안:** {suggestion}"
            inline_comments.append({"path": path, "line": line, "side": "RIGHT", "body": inline})
        else:
            off_diff_comments.append(item)

    walkthrough_parts = [
        marker,
        "## 📋 PR 주요 변경사항 요약",
        "",
        walkthrough or "변경사항 요약을 생성하지 못했습니다.",
    ]
    (ctx / "walkthrough_comment.md").write_text("\n".join(walkthrough_parts), encoding="utf-8")

    review_body_parts = [f"## {title}", "", review_summary]
    if off_diff_comments:
        review_body_parts.extend(["", "### 추가 코멘트 (diff 외 위치)", *off_diff_comments])

    payload = {
        "commit_id": meta["headRefOid"],
        "event": "COMMENT",
        "body": "\n".join(review_body_parts),
        "comments": inline_comments,
    }
    (ctx / "review_payload.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8"
    )

    fallback_parts = [f"## {title}", "", review_summary]
    if all_comments_md:
        fallback_parts.extend(["", "### 상세 리뷰 코멘트", *all_comments_md])
    (ctx / "fallback_comment.md").write_text("\n".join(fallback_parts), encoding="utf-8")

    slug, page = build_page(meta, structured, findings, title)
    (ctx / "page_slug").write_text(slug, encoding="utf-8")
    (ctx / "review_page.md").write_text(page, encoding="utf-8")


def build_page(
    meta: dict, structured: dict, findings: list[tuple[str, str, str, str, str]], author: str
) -> tuple[str, str]:
    """bookok-e.github.io의 content/pr-reviews 스키마(AGENTS.md 3-1)에 맞는 문서를 만든다.

    frontmatter는 JSON으로 쓴다. YAML의 부분집합이라 gray-matter가 그대로 읽고,
    모델 출력이 YAML 구조를 깨뜨리지 못한다.
    """
    number = int(meta["number"])
    branch = str(meta.get("headRefName", ""))
    slug = "-".join(
        filter(None, [f"pr-{number:03d}", re.sub(r"[^a-z0-9]+", "-", branch.lower()).strip("-")])
    )

    verdict = str(structured.get("verdict", ""))
    score = int(structured.get("score") or 0)
    counts: dict[str, int] = {}
    for sev, *_ in findings:
        counts[sev] = counts.get(sev, 0) + 1
    count_note = " · ".join(f"{k.title()} {v}" for k, v in counts.items())

    front = {
        "title": f"PR #{number}: {meta.get('title', '')}",
        "category": "pr-reviews",
        "date": datetime.now(ZoneInfo("Asia/Seoul")).date().isoformat(),
        "status": VERDICT_STATUS.get(verdict, "open"),
        "risk": structured.get("risk", "medium"),
        "summary": structured.get("summary", ""),
        "tags": structured.get("tags") or [],
        "author": author,
        "pr": {
            "number": number,
            # url: https://github.com/<owner>/<repo>/pull/<n>
            "repo": "/".join(str(meta.get("url", "")).split("/")[3:5]),
            "url": meta.get("url", ""),
            "state": meta.get("state", "OPEN"),
            "author": (meta.get("author") or {}).get("login", ""),
            "branch": branch,
            "base": meta.get("baseRefName", ""),
            "filesChanged": meta.get("changedFiles", 0),
            "additions": meta.get("additions", 0),
            "deletions": meta.get("deletions", 0),
        },
        "metrics": [
            {
                "label": "AI 종합 점수",
                "value": f"{score} / 100",
                "tone": "good" if score >= 85 else "warn" if score >= 70 else "danger",
            },
            {
                "label": "리뷰 지적사항",
                "value": f"{len(findings)}건" + (f" ({count_note})" if count_note else ""),
                "tone": "danger" if "BLOCKER" in counts else "warn" if findings else "good",
            },
        ],
        "review": {
            "verdict": verdict,
            "score": score,
            "highlights": structured.get("highlights") or [],
            "aiSummary": structured.get("summary", ""),
            "scores": structured.get("scores") or [],
            "findings": [
                {
                    "id": f"R{i}",
                    # 사이트 스키마엔 blocker가 없어 high로 표시하고 제목에 남긴다
                    "severity": "high" if sev == "BLOCKER" else sev.lower(),
                    "title": f"[BLOCKER] {head}" if sev == "BLOCKER" else head,
                    "location": loc,
                    "detail": body,
                    "fix": suggestion,
                }
                for i, (sev, head, loc, body, suggestion) in enumerate(findings, 1)
            ],
            "commits": [
                {
                    "sha": c.get("oid", "")[:7],
                    "title": c.get("messageHeadline", ""),
                    "desc": c.get("messageBody", ""),
                }
                for c in meta.get("commits") or []
            ],
        },
    }
    body = [
        "## 주요 변경사항",
        "",
        str(structured.get("walkthrough", "")).strip(),
        "",
        "## 리뷰 요약",
        "",
        str(structured.get("review_summary", "")).strip(),
        "",
    ]
    return slug, "---\n" + json.dumps(
        front, ensure_ascii=False, indent=2
    ) + "\n---\n\n" + "\n".join(body)


if __name__ == "__main__":
    main(sys.argv[1:4])
