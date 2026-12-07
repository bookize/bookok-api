"""머지 후 AI 감사 결과(JSON)를 GitHub Issue 생성 페이로드와 실행 요약으로 변환한다.

usage: post_audit.py <context_dir>
"""

import hashlib
import json
import sys
from pathlib import Path

ISSUE_SEVERITIES = ("critical", "high", "medium")
ALL_SEVERITIES = ("critical", "high", "medium", "low")


def _normalize_line(raw_line: object) -> int | None:
    if isinstance(raw_line, bool):
        return None
    if isinstance(raw_line, int):
        return raw_line if raw_line > 0 else None
    if isinstance(raw_line, str):
        stripped = raw_line.strip()
        if stripped.isascii() and stripped.isdigit():
            parsed = int(stripped)
            return parsed if parsed > 0 else None
    return None


def _clean_str(value: object) -> str:
    return str(value or "").strip()


def _build_issue_body(
    *,
    sev_upper: str,
    category: str,
    loc: str,
    body: str,
    suggestion: str,
    dedup_key: str,
    meta: dict[str, object],
) -> str:
    commit_sha = _clean_str(meta.get("sha"))
    short_sha = _clean_str(meta.get("short_sha")) or commit_sha[:7]
    commit_url = _clean_str(meta.get("url"))
    commit_msg = _clean_str(meta.get("message"))

    commit_ref = f"[`{short_sha}`]({commit_url})" if commit_url else f"`{short_sha}`"
    if commit_msg:
        commit_ref = f"{commit_ref} ({commit_msg})"

    lines = [
        f"<!-- ai-audit-key:{dedup_key} -->",
        "## 사후 감사 지적사항",
        "",
        f"- **심각도:** `{sev_upper}`",
        f"- **분류:** `{category}`",
        f"- **대상 커밋:** {commit_ref}",
    ]

    pr = meta.get("pr")
    if isinstance(pr, dict) and pr.get("number"):
        pr_num = pr["number"]
        pr_title = _clean_str(pr.get("title"))
        pr_url = _clean_str(pr.get("url"))
        pr_ref = f"[#{pr_num}]({pr_url})" if pr_url else f"#{pr_num}"
        if pr_title:
            pr_ref = f"{pr_ref} ({pr_title})"
        lines.append(f"- **연결된 PR:** {pr_ref}")

    lines.extend(
        [
            f"- **위치:** `{loc}`",
            "",
            "### 문제 및 영향",
            "",
            body,
        ]
    )

    if suggestion:
        lines.extend(["", "### 권장 수정안", "", suggestion])

    return "\n".join(lines) + "\n"


def build_audit_outputs(
    meta: dict[str, object], structured: dict[str, object]
) -> tuple[list[dict[str, object]], str]:
    commit_sha = _clean_str(meta.get("sha"))
    short_sha = _clean_str(meta.get("short_sha")) or commit_sha[:7]
    overall_risk = (_clean_str(structured.get("overall_risk")) or "low").lower()
    summary = _clean_str(structured.get("summary"))

    counts: dict[str, int] = {sev: 0 for sev in ALL_SEVERITIES}
    issues: list[dict[str, object]] = []
    seen_keys: set[str] = set()
    low_items: list[str] = []

    raw_findings = structured.get("findings")
    findings = raw_findings if isinstance(raw_findings, list) else []

    for item in findings:
        if not isinstance(item, dict):
            continue
        sev = (_clean_str(item.get("severity")) or "low").lower()
        if sev not in ALL_SEVERITIES:
            sev = "low"
        category = _clean_str(item.get("category")) or "bug"
        path = _clean_str(item.get("path")).removeprefix("./")
        line = _normalize_line(item.get("line"))
        head = _clean_str(item.get("title"))
        body = _clean_str(item.get("body"))
        suggestion = _clean_str(item.get("suggestion"))
        if not path or not body:
            continue

        counts[sev] += 1
        loc = f"{path}:{line}" if line is not None else path

        if sev not in ISSUE_SEVERITIES:
            title_part = f"{head} — {body}" if head else body
            low_items.append(f"- **[LOW]** `{loc}` — {title_part}")
            continue

        sev_upper = sev.upper()
        issue_head = head or loc
        dedup_seed = f"{path}:{category}:{head.lower()}"
        dedup_key = hashlib.sha256(dedup_seed.encode("utf-8")).hexdigest()[:12]
        if dedup_key in seen_keys:
            continue
        seen_keys.add(dedup_key)
        issue_body = _build_issue_body(
            sev_upper=sev_upper,
            category=category,
            loc=loc,
            body=body,
            suggestion=suggestion,
            dedup_key=dedup_key,
            meta=meta,
        )
        issues.append(
            {
                "dedup_key": dedup_key,
                "severity": sev,
                "title": f"[Audit][{sev_upper}] {issue_head}",
                "labels": ["ai-audit", f"severity:{sev}"],
                "body": issue_body,
            }
        )

    summary_lines = [
        f"## Post-Merge AI Audit (`{short_sha}`)",
        "",
        f"- **종합 위험도:** `{overall_risk.upper()}`",
        f"- **요약:** {summary or '요약 없음'}",
        (
            f"- **지적사항:** Critical {counts['critical']}건 · High {counts['high']}건 · "
            f"Medium {counts['medium']}건 · Low {counts['low']}건"
        ),
        f"- **이슈 생성 대상 (`critical | high | medium`):** {len(issues)}건",
    ]
    if low_items:
        summary_lines.extend(["", "### 참고 (Low — 이슈 미생성)", *low_items])

    return issues, "\n".join(summary_lines) + "\n"


def main(argv: list[str]) -> None:
    """<ctx>의 commit_meta.json·result.json을 읽어 이슈 목록과 요약 마크다운을 쓴다."""
    ctx = Path(argv[0])
    meta = json.loads((ctx / "commit_meta.json").read_text(encoding="utf-8"))
    structured = json.loads((ctx / "result.json").read_text(encoding="utf-8"))

    issues, summary_md = build_audit_outputs(meta, structured)
    (ctx / "issues_to_create.json").write_text(
        json.dumps(issues, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (ctx / "audit_summary.md").write_text(summary_md, encoding="utf-8")


if __name__ == "__main__":
    main(sys.argv[1:2])
