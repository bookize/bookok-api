"""작업 의도 훅(.claude/hooks/require_intent_issue.py)을 임시 저장소와 가짜 gh로 확인한다."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / ".claude/hooks/require_intent_issue.py"
FILLED = "\n".join(f"## {s}\n내용\n" for s in ("문제", "원하는 결과", "영향", "제약", "열린 질문"))


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)  # noqa: S603, S607


class Repo:
    def __init__(self, path: Path, bin_dir: Path) -> None:
        self.path = path
        self.bin_dir = bin_dir

    def gh(self, *, state: str = "OPEN", body: str = FILLED, kind: str = "issues") -> None:
        issue = {"state": state, "body": body, "url": f"https://github.com/o/r/{kind}/12"}
        (self.bin_dir / "out.json").write_text(json.dumps(issue), encoding="utf-8")
        self._script('cat "$(dirname "$0")/out.json"')

    def gh_fails(self, message: str) -> None:
        self._script(f'echo "{message}" >&2; exit 1')

    def _script(self, line: str) -> None:
        gh = self.bin_dir / "gh"
        gh.write_text(f"#!/bin/sh\n{line}\n", encoding="utf-8")
        gh.chmod(0o755)

    def run(self, tool: str = "Edit", *, ci: bool = False, **tool_input: str) -> str | None:
        """막은 이유. 막지 않았으면 None."""
        if not tool_input:
            tool_input = {"file_path": str(self.path / "app/new/a.py")}
        event = {"tool_name": tool, "tool_input": tool_input, "cwd": str(self.path)}
        env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "GITHUB_"))}
        env |= {
            "PATH": f"{self.bin_dir}{os.pathsep}{env['PATH']}",
            "CLAUDE_PROJECT_DIR": str(self.path),
        }
        if ci:
            env["GITHUB_ACTIONS"] = "true"
        done = subprocess.run(  # noqa: S603
            [sys.executable, str(HOOK)],
            input=json.dumps(event),
            capture_output=True,
            text=True,
            env=env,
            check=True,
        )
        if not done.stdout:
            return None
        output = json.loads(done.stdout)["hookSpecificOutput"]
        assert output["permissionDecision"] == "deny"
        return output["permissionDecisionReason"]


@pytest.fixture
def repo(tmp_path: Path) -> Repo:
    path, bin_dir = tmp_path / "repo", tmp_path / "bin"
    path.mkdir()
    bin_dir.mkdir()
    _git(path, "init", "-b", "main")
    (path / ".gitignore").write_text(".env\n", encoding="utf-8")
    result = Repo(path, bin_dir)
    result.gh()
    return result


def test_blocks_edit_without_issue(repo: Repo) -> None:
    assert "main" in (repo.run() or "")
    _git(repo.path, "switch", "-c", "feat/stats")
    reason = repo.run("Write") or ""
    assert "연결된 이슈가 없다" in reason
    assert "gh issue create" in reason


@pytest.mark.parametrize("branch", ["feat/12-stats", "fix/12", "12-stats"])
def test_branch_number_links_issue(repo: Repo, branch: str) -> None:
    _git(repo.path, "switch", "-c", branch)
    assert repo.run() is None


def test_git_config_links_issue(repo: Repo) -> None:
    _git(repo.path, "switch", "-c", "feat/v2-stats")
    assert repo.run() is not None
    _git(repo.path, "config", "branch.feat/v2-stats.issue", "12")
    assert repo.run() is None


@pytest.mark.parametrize(
    ("issue", "expected"),
    [
        ({"state": "CLOSED"}, "닫혀 있다"),
        ({"kind": "pull"}, "PR이다"),
        ({"body": FILLED.replace("## 제약\n내용", "## 제약\n<!-- 안내 -->")}, "제약"),
        ({"body": ""}, "문제, 원하는 결과"),
    ],
)
def test_blocks_unusable_issue(repo: Repo, issue: dict[str, str], expected: str) -> None:
    _git(repo.path, "switch", "-c", "feat/12-stats")
    repo.gh(**issue)
    assert expected in (repo.run() or "")


def test_missing_issue_blocks_but_network_failure_does_not(repo: Repo) -> None:
    _git(repo.path, "switch", "-c", "feat/12-stats")
    repo.gh_fails("GraphQL: Could not resolve to an issue or pull request with the number of 12.")
    assert "이슈가 없다" in (repo.run() or "")
    repo.gh_fails("error connecting to api.github.com")
    assert repo.run() is None


@pytest.mark.parametrize(
    ("command", "blocked"),
    [
        ("git commit -m x", True),
        ("git add . && git -C . commit -m x", True),
        ("gh pr create --draft", True),
        ("git status", False),
        ("git log --grep=commit", False),
        ("gh issue create --body-file x.md", False),
    ],
)
def test_bash_blocks_only_commit_and_pr(repo: Repo, command: str, blocked: bool) -> None:
    assert (repo.run("Bash", command=command) is not None) is blocked


def test_ignored_and_outside_files_pass(repo: Repo, tmp_path: Path) -> None:
    assert repo.run(file_path=str(repo.path / ".env")) is None
    assert repo.run(file_path=str(tmp_path / "note.md")) is None


def test_ci_passes(repo: Repo) -> None:
    assert repo.run(ci=True) is None


def test_template_has_required_sections() -> None:
    template = (ROOT / ".github/ISSUE_TEMPLATE/intent.md").read_text(encoding="utf-8")
    for section in ("문제", "원하는 결과", "영향", "제약", "열린 질문"):
        assert f"\n## {section}\n" in template


def test_settings_run_hook_and_hide_attribution() -> None:
    settings = json.loads((ROOT / ".claude/settings.json").read_text(encoding="utf-8"))
    assert settings["attribution"] == {"commit": "", "pr": "", "sessionUrl": False}
    hooks = str(settings["hooks"]["PreToolUse"])
    assert "require_intent_issue.py" in hooks
    assert "limit_doc_lines.py" in hooks


def test_settings_guard_destructive_jobs() -> None:
    """삭제·이관 작업은 거부하거나 매번 확인한다(docs/operations.md '삭제·이관 작업')."""
    settings = json.loads((ROOT / ".claude/settings.json").read_text(encoding="utf-8"))
    for decision, jobs in {
        "deny": ("purge", "delete_accounts", "migrate_kids"),
        "ask": ("purge_emails", "import_kids_firebase"),
    }.items():
        for job in jobs:
            assert f"Bash(*python* -m jobs.{job})" in settings["permissions"][decision]
