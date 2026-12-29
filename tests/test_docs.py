"""문서가 가리키는 파일과 절이 실제로 있는지 확인한다. 옮기거나 지운 뒤 남은 참조를 잡는다."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCS = [
    ROOT / "CLAUDE.md",
    ROOT / "README.md",
    ROOT / "tests/eval/README.md",
    *sorted((ROOT / "docs").glob("*.md")),
]
_LINK = re.compile(r"\]\(([^)\s]+)\)")
_CODE_PATH = re.compile(r"`((?:app|docs|jobs|migrations|migrations_web|scripts|tests)/[\w./-]*)`")
_DOC_REF = re.compile(r"(?<![\w./-])docs/([\w-]+\.md)(?: '([^'\n]+)')?")
_HEADING = re.compile(r"^#+ (.+)$", re.M)
_SOURCES = ("app", "jobs", "tests", "migrations", "migrations_web", "scripts", ".github")
_TEXT_SUFFIXES = {".py", ".md", ".yml", ".yaml"}


def _anchor(heading: str) -> str:
    """GitHub이 제목으로 만드는 앵커."""
    return re.sub(r"[^\w\- ]", "", heading.lower()).replace(" ", "-")


def _headings(path: Path) -> list[str]:
    return _HEADING.findall(path.read_text(encoding="utf-8"))


def test_links_and_paths_in_docs_exist() -> None:
    broken = []
    for doc in DOCS:
        text = doc.read_text(encoding="utf-8")
        for link in _LINK.findall(text):
            if link.startswith(("http://", "https://")):
                continue
            name, _, anchor = link.partition("#")
            target = doc.parent / name if name else doc
            if not target.exists():
                broken.append(f"{doc.name}: {link}")
            elif anchor and anchor not in map(_anchor, _headings(target)):
                broken.append(f"{doc.name}: {link}")
        broken += [f"{doc.name}: {p}" for p in _CODE_PATH.findall(text) if not (ROOT / p).exists()]
    assert broken == []


def test_doc_references_in_code_exist() -> None:
    """코드 주석의 `docs/<파일>.md '<절>'`."""
    files = [ROOT / "CLAUDE.md", ROOT / ".env.example"]
    for source in _SOURCES:
        files += [p for p in (ROOT / source).rglob("*") if p.suffix in _TEXT_SUFFIXES]
    broken = []
    for path in files:
        for doc, section in _DOC_REF.findall(path.read_text(encoding="utf-8")):
            target = ROOT / "docs" / doc
            if not target.exists() or (section and section not in _headings(target)):
                broken.append(f"{path.relative_to(ROOT)}: docs/{doc} {section}".rstrip())
    assert broken == []


def test_docs_stay_within_200_lines() -> None:
    """Claude Code의 수정은 `.claude/hooks/limit_doc_lines.py`가 먼저 막는다."""
    docs = [ROOT / "CLAUDE.md", *(ROOT / "docs").glob("*.md")]
    lines = {d.name: len(d.read_text(encoding="utf-8").splitlines()) for d in docs}
    assert {name: n for name, n in lines.items() if n > 200} == {}
