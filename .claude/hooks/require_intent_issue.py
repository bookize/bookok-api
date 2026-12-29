"""작업 의도가 이슈로 올라와 있어야 파일 수정과 커밋을 허용하는 PreToolUse 훅.

브랜치와 이슈는 둘 중 하나로 잇는다.
- 브랜치 이름의 번호: `feat/123-kids-stats`
- git 설정: `git config branch.<브랜치>.issue 123` (이름에 번호가 없는 브랜치)

이슈가 열려 있고 템플릿의 다섯 항목이 채워져 있는지 gh로 확인한다. gh가 없거나 네트워크가 안 되면
이슈 번호만 확인하고 통과시킨다. 셸로 고친 파일은 커밋할 때 걸린다.
개발자 컴퓨터의 `python3`로 실행하므로 표준 라이브러리만 쓰고 3.9에서도 돌아가야 한다.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

TEMPLATE = ".github/ISSUE_TEMPLATE/intent.md"
SECTIONS = ("문제", "원하는 결과", "영향", "제약", "열린 질문")
CACHE_SECONDS = 600  # 수정할 때마다 GitHub을 부르지 않게 확인 결과를 잠시 둔다

_BRANCH_ISSUE = re.compile(r"(?:^|/)(\d+)(?:[-_]|$)")
_COMMIT = re.compile(r"\bgit\b[^\n;&|]*?\scommit(?=\s|$)|\bgh\s+pr\s+create\b")
_HEADING = re.compile(r"^#{1,6}[ \t]+(.+?)[ \t]*$", re.M)
_COMMENT = re.compile(r"<!--.*?-->", re.S)

HOW_TO = f"""\
이 저장소는 모든 작업의 의도를 GitHub 이슈에 먼저 남긴다. 이렇게 진행한다.
1. 같은 의도의 열린 이슈가 있는지 `gh issue list --search`로 찾는다. 있으면 그 이슈를 읽고 쓴다.
2. 없으면 {TEMPLATE} 형식으로 초안을 쓴다. \
문제·원하는 결과·제약이 분명하지 않으면 사용자에게 묻는다.
3. 공개 저장소이므로 초안을 사용자에게 보여 주고 확인받은 뒤 \
`gh issue create --body-file`로 올린다. \
회원·자녀 데이터, 키, 고치지 않은 보안 문제는 적지 않는다.
4. 새 작업이면 `git switch -c <종류>/<이슈번호>-<이름>`으로 브랜치를 만든다. \
쓰던 브랜치를 이어 쓰면 `git config branch.<브랜치>.issue <이슈번호>`로 잇는다.
훅을 끄거나 관계없는 이슈 번호를 넣어 넘어가지 않는다."""


def git(cwd: Path, *args: str) -> str | None:
    """git 출력. 실패하면 None."""
    done = subprocess.run(  # noqa: S603
        ["git", "-C", str(cwd), *args],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
    )
    return done.stdout.strip() if done.returncode == 0 else None


def common_dir(cwd: Path) -> Path | None:
    """저장소를 구분하는 값. worktree끼리는 같다."""
    out = git(cwd, "rev-parse", "--git-common-dir")
    return (cwd / out).resolve() if out else None


def target_dir(event: dict) -> Path | None:
    """확인할 작업 폴더. 이 저장소의 수정이나 커밋이 아니면 None."""
    tool_input = event.get("tool_input") or {}
    cwd = Path(event.get("cwd") or ".").resolve()
    if event.get("tool_name") == "Bash":
        return cwd if _COMMIT.search(tool_input.get("command") or "") else None

    name = tool_input.get("file_path") or tool_input.get("notebook_path")
    if not name:
        return None
    path = (cwd / name).resolve()
    folder = path.parent
    while not folder.is_dir():
        folder = folder.parent
    # 커밋되지 않는 파일(.env 등)은 의도가 필요 없다
    if git(folder, "check-ignore", "-q", str(path)) is not None:
        return None
    return folder


def linked_issue(cwd: Path, branch: str) -> str | None:
    configured = git(cwd, "config", "--get", f"branch.{branch}.issue")
    if configured:
        return configured.lstrip("#")
    found = _BRANCH_ISSUE.search(branch)
    return found.group(1) if found else None


def empty_sections(body: str) -> list[str]:
    """없거나 비어 있는 템플릿 항목."""
    text = _COMMENT.sub("", body.replace("\r\n", "\n"))
    parts = _HEADING.split(text)
    filled = {title for title, content in zip(parts[1::2], parts[2::2]) if content.strip()}  # noqa: B905
    return [s for s in SECTIONS if s not in filled]


def issue_problem(cwd: Path, number: str) -> str | None:
    """이슈를 의도로 쓸 수 없는 이유. 쓸 수 있거나 확인할 수 없으면 None."""
    if not number.isdigit():
        return f"이슈 번호가 숫자가 아니다: {number}"
    base = common_dir(cwd)
    cache = base / "claude-intent" / number if base else None
    if cache and cache.exists() and time.time() - cache.stat().st_mtime < CACHE_SECONDS:
        return None
    try:
        done = subprocess.run(  # noqa: S603
            ["gh", "issue", "view", number, "--json", "state,body,url"],  # noqa: S607
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if done.returncode != 0:
        missing = "Could not resolve to an issue" in done.stderr
        return f"#{number} 이슈가 없다." if missing else None
    issue = json.loads(done.stdout)
    if "/pull/" in issue["url"]:
        return f"#{number}은 이슈가 아니라 PR이다."
    if issue["state"] != "OPEN":
        return f"#{number} 이슈가 닫혀 있다. 이어지는 작업이면 다시 열고, 아니면 새 이슈를 쓴다."
    empty = empty_sections(issue["body"] or "")
    if empty:
        return (
            f"#{number} 이슈 본문에 빠지거나 빈 항목이 있다: {', '.join(empty)}. "
            "기존 내용은 두고 이 항목만 채운다. 고칠 내용을 사용자에게 먼저 확인받는다."
        )
    if cache:
        cache.parent.mkdir(exist_ok=True)
        cache.touch()
    return None


def reason_to_deny(event: dict) -> str | None:
    cwd = target_dir(event)
    project = Path(os.environ.get("CLAUDE_PROJECT_DIR") or event.get("cwd") or ".")
    if cwd is None or common_dir(cwd) is None or common_dir(cwd) != common_dir(project):
        return None
    branch = git(cwd, "symbolic-ref", "--short", "-q", "HEAD")
    if not branch:  # 리베이스 중이거나 특정 커밋을 보는 중
        return None
    if branch == "main":
        return "main에서는 바로 작업하지 않는다."
    number = linked_issue(cwd, branch)
    if number is None:
        return f"`{branch}` 브랜치에 연결된 이슈가 없다."
    return issue_problem(cwd, number)


def main() -> None:
    if os.environ.get("GITHUB_ACTIONS") == "true":  # CI의 자동 수정은 이미 열린 PR에서 돈다
        return
    reason = reason_to_deny(json.load(sys.stdin))
    if reason is None:
        return  # 결정하지 않는다. 평소 권한 확인을 그대로 거친다
    decision = {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": f"{reason}\n\n{HOW_TO}",
    }
    print(json.dumps({"hookSpecificOutput": decision}, ensure_ascii=False))


if __name__ == "__main__":
    main()
