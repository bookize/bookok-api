"""auto-fix 결과로 각 스레드의 "수정 중" 답글을 어떻게 바꾸고 어떤 스레드를 해결할지 정한다.

usage: post_fix.py <context_dir> <run_url>

입력(<context_dir>):
- targets.json: [{key, thread_id, reply_id}] 수정 대상 스레드와 "수정 중" 답글
- result.json: 모델 출력 {results: [{key, status, note}]} (없거나 비어도 된다)
- outcome.json: {status: pushed|nochange|aborted|failed, sha?, reason?}
출력(<context_dir>):
- actions.json: [{reply_id, thread_id, body, resolve}]

스레드는 수정 커밋을 실제로 푸시했고 모델이 fixed라고 답한 경우에만 해결한다.
"""

import json
import sys
from pathlib import Path
from typing import Any


def _load(path: Path) -> Any:
    """JSON 파일을 읽는다. 없거나 비면 None."""
    if not path.exists():
        return None
    text = path.read_text(encoding="utf-8").strip()
    return json.loads(text) if text else None


def decide(targets: list[dict], results: list[dict], outcome: dict, run_url: str) -> list[dict]:
    by_key = {str(r.get("key")): r for r in results if isinstance(r, dict)}
    status = outcome.get("status")
    sha = str(outcome.get("sha") or "")[:7]
    reason = str(outcome.get("reason") or "").strip()
    actions = []

    for t in targets:
        r = by_key.get(t["key"], {})
        verdict = r.get("status")
        note = str(r.get("note") or "").strip()
        resolve = False

        if status == "failed":
            body = f"❌ 자동 수정에 실패했습니다. ([실행 로그]({run_url}))"
        elif status == "aborted":
            body = f"⏭️ 자동 수정을 반영하지 않았습니다: {reason or '사유 없음'}"
        elif verdict == "fixed" and status == "pushed":
            body = f"✅ `{sha}`에 반영했습니다. 수정 커밋도 AI 리뷰를 다시 거칩니다."
            if note:
                body += f"\n\n{note}"
            resolve = True
        elif verdict == "fixed":
            body = "⚠️ 수정했다고 판단했지만 변경 사항이 없어 반영하지 않았습니다."
        elif verdict == "needs_human":
            body = f"🙋 사람 판단이 필요해 자동 수정하지 않았습니다: {note or '사유 없음'}"
        else:
            body = f"⚠️ 자동 수정하지 않았습니다: {note or '사유 없음'}"

        actions.append(
            {
                "reply_id": t["reply_id"],
                "thread_id": t["thread_id"],
                "body": body,
                "resolve": resolve,
            }
        )
    return actions


def main(argv: list[str]) -> int:
    ctx, run_url = Path(argv[0]), argv[1]
    targets = _load(ctx / "targets.json") or []
    result = _load(ctx / "result.json")
    outcome = _load(ctx / "outcome.json") or {"status": "failed"}
    results = (result.get("results") if isinstance(result, dict) else None) or []
    actions = decide(targets, results, outcome, run_url)
    (ctx / "actions.json").write_text(json.dumps(actions, ensure_ascii=False), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:3]))
