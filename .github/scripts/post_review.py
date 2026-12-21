"""AI 리뷰 결과(JSON)를 PR 요약 코멘트와 Review 페이로드로 변환한다.

usage:
  post_review.py <context_dir> <marker> [--model MODEL]
  post_review.py <context_dir> <marker> --carry-forward <prev_summary_path>

입력(<context_dir>): pr_meta.json, pr_diff.patch, result.json,
                     prior_threads.json(선택), review_scope.json(선택)
출력(<context_dir>):
- summary_comment.md: 임시 "리뷰 중" 코멘트를 대체할 변경사항 요약 (리뷰한 커밋 마커 포함)
- review_payload.json: 인라인 스레드 리뷰 (comments가 비면 게시하지 않는다)
- open_threads: 게시 후 남는 미해결 AI 스레드 수 (auto-fix 실행 여부 판단용)

리뷰는 스레드를 해결하지 않는다. 해결은 auto-fix(자기가 고친 스레드)나 사람이 한다.

모든 지적(critical·high·medium)은 머지를 막는 스레드가 되어야 하므로,
diff 밖 위치를 가리키면 diff 안의 가장 가까운 라인에 단다. 달 곳이 없으면 종료 코드 2로 실패한다.
"""

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

SEVERITIES = ("critical", "high", "medium")
KEY_MARKER = "<!-- ai-review-key:{} -->"
SHA_MARKER = "<!-- ai-review-sha:{} -->"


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


def normalize_key(raw: object, path: str, title: str) -> str:
    """모델이 준 key를 마커에 안전한 문자만 남겨 정규화한다. 비면 경로·제목 해시로 만든다."""
    key = re.sub(r"[^a-z0-9._:/-]+", "-", str(raw or "").strip().lower()).strip("-")[:80]
    if key:
        return key
    return "auto-" + hashlib.sha256(f"{path}\n{title}".encode()).hexdigest()[:12]


def extract_key(body: str) -> str | None:
    m = re.search(r"<!-- ai-review-key:(\S+) -->", body or "")
    return m.group(1) if m else None


def anchor(path: str, line: object, valid: set[tuple[str, int]]) -> tuple[str, int, bool] | None:
    """(path, line)을 diff 안의 라인으로 옮긴다. 반환: (path, line, 옮겼는지) 또는 None."""
    if isinstance(line, int) and (path, line) in valid:
        return path, line, False
    same_file = sorted(n for p, n in valid if p == path)
    if same_file:
        target = line if isinstance(line, int) else 0
        return path, min(same_file, key=lambda n: (abs(n - target), n)), True
    if valid:
        first_path, first_line = min(valid)
        return first_path, first_line, True
    return None


def _clean_path(raw: object, valid: set[tuple[str, int]]) -> str:
    path = str(raw or "").strip().removeprefix("./")
    # 모델이 diff 헤더의 a/·b/ 접두사를 그대로 따라 쓴 경우
    if path.startswith(("a/", "b/")) and any(p == path[2:] for p, _ in valid):
        return path[2:]
    return path


def build_inline_body(c: dict, key: str, moved_from: str | None) -> str:
    sev = c["severity"].upper()
    parts = [f"**[{sev}] {c['title']}**".rstrip()]
    if moved_from:
        parts.append(
            f"> 📍 지적 위치 `{moved_from}`가 diff 밖이라 가장 가까운 변경 라인에 남깁니다."
        )
    if c["intent"]:
        parts.append(f"**의도와 맥락**\n{c['intent']}")
    if c["concern"]:
        parts.append(f"**문제**\n{c['concern']}")
    if c["suggestion"]:
        parts.append(f"**제안**\n{c['suggestion']}")
    parts.append(KEY_MARKER.format(key))
    return "\n\n".join(parts)


def carry_forward_summary(prev_summary: str, marker: str, head_sha: str) -> str:
    """이전 요약 코멘트의 본문을 유지한 채 리뷰 대상 커밋 SHA만 최신 커밋으로 갱신한다."""
    text = prev_summary.strip()
    if text.startswith(marker):
        text = text[len(marker) :].lstrip()
    text = re.sub(
        r"### 🤖 AI 리뷰 결과 \(`[0-9a-f]+`\)",
        f"### 🤖 AI 리뷰 결과 (`{head_sha[:7]}`)",
        text,
    )
    sha_tag = SHA_MARKER.format(head_sha)
    if re.search(r"<!-- ai-review-sha:[0-9a-f]+ -->", text):
        text = re.sub(r"<!-- ai-review-sha:[0-9a-f]+ -->", sha_tag, text)
    else:
        text = f"{text}\n\n{sha_tag}"
    return f"{marker}\n{text}\n"


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="post_review.py")
    parser.add_argument("context_dir", type=Path)
    parser.add_argument("marker")
    parser.add_argument("--model", default="")
    parser.add_argument("--carry-forward", type=Path, default=None)
    return parser.parse_args(argv)


def main(argv: list[str]) -> int:
    args = _parse_args(argv)
    ctx, marker = args.context_dir, args.marker

    meta = json.loads((ctx / "pr_meta.json").read_text(encoding="utf-8"))
    prior_path = ctx / "prior_threads.json"
    prior = json.loads(prior_path.read_text(encoding="utf-8")) if prior_path.exists() else []
    head = meta["headRefOid"]

    if args.carry_forward is not None:
        prev_summary = args.carry_forward.read_text(encoding="utf-8")
        (ctx / "summary_comment.md").write_text(
            carry_forward_summary(prev_summary, marker, head), encoding="utf-8"
        )
        empty_payload = {"commit_id": head, "event": "COMMENT", "body": "", "comments": []}
        (ctx / "review_payload.json").write_text(
            json.dumps(empty_payload, ensure_ascii=False), encoding="utf-8"
        )
        remaining = sum(1 for t in prior if not t.get("isResolved"))
        (ctx / "open_threads").write_text(str(remaining), encoding="utf-8")
        return 0

    result = json.loads((ctx / "result.json").read_text(encoding="utf-8"))
    scope_path = ctx / "review_scope.json"
    scope = json.loads(scope_path.read_text(encoding="utf-8")) if scope_path.exists() else {}
    verify_stats_path = ctx / "verify_stats.json"
    verify_stats = (
        json.loads(verify_stats_path.read_text(encoding="utf-8"))
        if verify_stats_path.exists()
        else {}
    )
    valid = parse_valid_right_lines(
        (ctx / "pr_diff.patch").read_bytes().decode("utf-8", errors="replace")
    )

    prior_keys = {t["key"] for t in prior if t.get("key")}
    inline: list[dict] = []
    new_keys: set[str] = set()
    counts = dict.fromkeys(SEVERITIES, 0)
    unplaceable: list[str] = []
    skipped_dup = 0

    for raw in result.get("comments") or []:
        sev = str(raw.get("severity", "")).strip().lower()
        if sev == "low":
            continue
        line = raw.get("line")
        if isinstance(line, str) and line.strip().isdigit():  # 모델이 "12"처럼 문자열로 준 경우
            line = int(line)
        path = _clean_path(raw.get("path"), valid)
        c = {
            # 알 수 없는 등급은 막는 쪽(medium)으로 본다
            "severity": sev if sev in SEVERITIES else "medium",
            "title": str(raw.get("title", "")).strip(),
            "intent": str(raw.get("intent", "")).strip(),
            "concern": str(raw.get("concern", "")).strip(),
            "suggestion": str(raw.get("suggestion", "")).strip(),
        }
        if not path or not (c["concern"] or c["title"]):
            continue
        key = normalize_key(raw.get("key"), path, c["title"])
        if key in prior_keys or key in new_keys:
            skipped_dup += 1
            continue

        placed = anchor(path, line, valid)
        loc = f"{path}:{line}" if isinstance(line, int) else path
        if placed is None:
            unplaceable.append(loc)
            continue
        new_keys.add(key)
        counts[c["severity"]] += 1
        p, n, moved = placed
        inline.append(
            {
                "path": p,
                "line": n,
                "side": "RIGHT",
                "body": build_inline_body(c, key, loc if moved else None),
            }
        )

    count_note = " · ".join(f"{s.upper()} {n}" for s, n in counts.items() if n)
    review_body = [
        "## 🤖 AI 리뷰",
        "",
        f"새 지적 {len(inline)}건 ({count_note}). 모든 스레드를 해결해야 머지됩니다.",
        "의도된 동작이라면 스레드에 이유를 답글로 남기고 해결하세요.",
    ]
    payload = {
        "commit_id": meta["headRefOid"],
        "event": "COMMENT",
        "body": "\n".join(review_body),
        "comments": inline,
    }
    (ctx / "review_payload.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8"
    )

    # 판정은 모델 출력이 아니라 실제로 남는 미해결 AI 스레드로 정한다
    remaining = sum(1 for t in prior if not t.get("isResolved"))
    (ctx / "open_threads").write_text(str(len(inline) + remaining), encoding="utf-8")
    if scope.get("mode") == "incremental":
        scope_note = f"증분 (`{str(scope['base'])[:7]}..{head[:7]}`)"
    else:
        scope_note = "PR 전체"
    verdict = "Request Changes" if inline or remaining else "Approve"
    status = [
        f"- 판정: **{verdict}**",
        f"- 리뷰 범위: {scope_note}",
    ]
    model = str(args.model or "").strip()
    if model:
        status.append(f"- 모델: `{model}`")
    status.append(f"- 새 스레드: {len(inline)}건" + (f" ({count_note})" if count_note else ""))
    if remaining:
        status.append(f"- 아직 해결되지 않은 이전 스레드: {remaining}건")
    verify_candidates = int(verify_stats.get("candidates") or 0)
    if verify_candidates > 0:
        verify_kept = int(verify_stats.get("kept") or 0)
        verify_dropped = int(verify_stats.get("dropped_fp") or 0)
        status.append(
            f"- 교차 검증: 후보 {verify_candidates}건 중 {verify_kept}건 통과 "
            f"(오탐 {verify_dropped}건 제외)"
        )
    if skipped_dup:
        status.append(f"- 이전 리뷰와 같은 지적 {skipped_dup}건은 다시 달지 않았습니다.")
    summary = [
        marker,
        "## 📋 변경사항 요약",
        "",
        str(result.get("change_summary") or "").strip() or "변경사항 요약을 생성하지 못했습니다.",
        "",
        f"### 🤖 AI 리뷰 결과 (`{head[:7]}`)",
        "",
        *status,
        "",
        # 다음 리뷰가 증분 범위를 정할 때 읽는다
        SHA_MARKER.format(head),
    ]
    (ctx / "summary_comment.md").write_text("\n".join(summary) + "\n", encoding="utf-8")

    if unplaceable:
        print(
            "::error::diff에 RIGHT 라인이 없어 지적을 스레드로 달 수 없습니다: "
            + ", ".join(unplaceable),
            file=sys.stderr,
        )
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
