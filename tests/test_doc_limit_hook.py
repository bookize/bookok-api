"""문서 줄 수 훅(.claude/hooks/limit_doc_lines.py)을 임시 저장소에서 확인한다."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / ".claude/hooks/limit_doc_lines.py"


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    (tmp_path / ".git").mkdir()
    (tmp_path / "docs/sub").mkdir(parents=True)
    return tmp_path


def denied(path: Path, **tool_input: object) -> bool:
    event = {"cwd": str(path.parent), "tool_input": {"file_path": str(path), **tool_input}}
    done = subprocess.run(  # noqa: S603
        [sys.executable, str(HOOK)],
        input=json.dumps(event),
        capture_output=True,
        text=True,
        check=True,
    )
    return '"deny"' in done.stdout


@pytest.mark.parametrize("name", ["CLAUDE.md", "docs/design.md", "docs/operations.md"])
def test_write_over_limit_is_denied(repo: Path, name: str) -> None:
    assert not denied(repo / name, content="a\n" * 200)
    assert denied(repo / name, content="a\n" * 201)


@pytest.mark.parametrize("name", ["README.md", "docs/sub/plan.md", "docs/a.json"])
def test_other_files_pass(repo: Path, name: str) -> None:
    assert not denied(repo / name, content="a\n" * 300)


def test_edit_counts_result(repo: Path) -> None:
    doc = repo / "docs/design.md"
    doc.write_text("first\n" + "a\n" * 199, encoding="utf-8")
    assert not denied(doc, old_string="first", new_string="1")
    assert denied(doc, old_string="first", new_string="1\n2")
    assert denied(doc, old_string="a\n", new_string="a\nb\n", replace_all=True)


def test_long_doc_can_only_shrink(repo: Path) -> None:
    doc = repo / "docs/design.md"
    doc.write_text("first\nsecond\n" + "a\n" * 300, encoding="utf-8")
    assert not denied(doc, old_string="first\n", new_string="")
    assert denied(doc, old_string="first", new_string="1")
