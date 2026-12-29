"""CLAUDE.md와 docs/*.md가 200줄을 넘게 되는 수정을 막는 PreToolUse 훅.

길어지면 지시를 덜 따르고 코드와 어긋나기 쉽다. 이미 넘은 문서를 줄이는 수정은 막지 않는다.
셸이나 사람이 고친 파일은 tests/test_docs.py가 CI에서 잡는다.
개발자 컴퓨터의 `python3`로 실행하므로 표준 라이브러리만 쓰고 3.9에서도 돌아가야 한다.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

MAX_LINES = 200


def is_limited(path: Path) -> bool:
    """저장소 최상위의 CLAUDE.md와 docs/ 바로 아래 문서. worktree 안의 문서도 본다."""
    root = path.parent.parent if path.parent.name == "docs" else path.parent
    in_place = path.name == "CLAUDE.md" if root == path.parent else path.suffix == ".md"
    return in_place and (root / ".git").exists()


def edited(current: str, tool_input: dict) -> str:
    """수정한 뒤의 내용. Write는 `content`, Edit은 `old_string`을 `new_string`으로 바꾼 값."""
    if "content" in tool_input:
        return tool_input["content"]
    count = -1 if tool_input.get("replace_all") else 1
    return current.replace(tool_input["old_string"], tool_input["new_string"], count)


def main() -> None:
    event = json.load(sys.stdin)
    tool_input = event["tool_input"]
    path = Path(event.get("cwd") or os.getcwd(), tool_input["file_path"]).resolve()
    if not is_limited(path):
        return
    current = path.read_text(encoding="utf-8") if path.exists() else ""
    before = len(current.splitlines())
    after = len(edited(current, tool_input).splitlines())
    if after <= max(MAX_LINES, before - 1):
        return
    reason = (
        f"{path.name}이 {after}줄이 된다. {MAX_LINES}줄을 넘길 수 없다. "
        "코드나 openapi.json에서 보이는 내용과 진행 상태는 빼고, 한 파일에만 해당하는 이유는 "
        "그 코드의 주석으로 옮긴다. 문서를 새로 나누거나 줄을 이어 붙여 넘어가지 않는다."
    )
    decision = {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": reason,
    }
    print(json.dumps({"hookSpecificOutput": decision}, ensure_ascii=False))


if __name__ == "__main__":
    main()
