import importlib.util
import io
import json
import sys
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "post_fix", Path(__file__).parents[1] / ".github/scripts/post_fix.py"
)
assert _spec is not None
assert _spec.loader is not None
post_fix = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(post_fix)

TARGETS = [
    {"key": "a", "thread_id": "T1", "reply_id": 11},
    {"key": "b", "thread_id": "T2", "reply_id": 12},
    {"key": "c", "thread_id": "T3", "reply_id": 13},
    {"key": "d", "thread_id": "T4", "reply_id": 14},
]
RESULTS = [
    {"key": "a", "status": "fixed", "note": "폴백에 degraded를 기록"},
    {"key": "b", "status": "needs_human", "note": "스키마 변경 필요"},
    {"key": "c", "status": "skipped", "note": ""},
]


def test_pushed_resolves_only_fixed() -> None:
    actions = post_fix.decide(TARGETS, RESULTS, {"status": "pushed", "sha": "abc1234def"}, "u")

    assert [(a["reply_id"], a["resolve"]) for a in actions] == [
        (11, True),
        (12, False),
        (13, False),
        (14, False),  # 모델이 답하지 않은 스레드
    ]
    assert actions[0]["body"].startswith("✅ `abc1234`에 반영했습니다.")
    assert actions[0]["body"].endswith("폴백에 degraded를 기록")
    assert actions[1]["body"] == "🙋 사람 판단이 필요해 자동 수정하지 않았습니다: 스키마 변경 필요"
    assert actions[2]["body"] == "⚠️ 자동 수정하지 않았습니다: 사유 없음"
    assert actions[3]["body"] == "⚠️ 자동 수정하지 않았습니다: 사유 없음"


def test_nochange_never_resolves() -> None:
    actions = post_fix.decide(TARGETS[:1], RESULTS, {"status": "nochange"}, "u")
    assert actions[0]["resolve"] is False
    assert "변경 사항이 없어" in actions[0]["body"]


@pytest.mark.parametrize(
    ("outcome", "expected"),
    [
        (
            {"status": "aborted", "reason": "검사 실패"},
            "⏭️ 자동 수정을 반영하지 않았습니다: 검사 실패",
        ),
        ({"status": "failed"}, "❌ 자동 수정에 실패했습니다. ([실행 로그](https://run))"),
    ],
)
def test_abort_and_failure_apply_to_all(outcome: dict, expected: str) -> None:
    actions = post_fix.decide(TARGETS, RESULTS, outcome, "https://run")
    assert {a["body"] for a in actions} == {expected}
    assert not any(a["resolve"] for a in actions)


def test_main_defaults_to_failed_without_outcome(tmp_path: Path) -> None:
    (tmp_path / "targets.json").write_text(json.dumps(TARGETS[:1]))
    (tmp_path / "result.json").write_text("")

    assert post_fix.main([str(tmp_path), "https://run"]) == 0

    actions = json.loads((tmp_path / "actions.json").read_text())
    assert actions == [
        {
            "reply_id": 11,
            "thread_id": "T1",
            "body": "❌ 자동 수정에 실패했습니다. ([실행 로그](https://run))",
            "resolve": False,
        }
    ]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (b" M app/features/books/service.py\0", []),
        (b" M app/features/books/schemas.py\0", ["app/features/books/schemas.py"]),
        (b"?? migrations/0099_new.py\0", ["migrations/0099_new.py"]),
        (b"R  moved.md\0CLAUDE.md\0", ["CLAUDE.md"]),
        (b"R  app/schemas.py\0tmp.py\0", ["app/schemas.py"]),
        (b"C  docs/copy.lock\0uv.lock\0", ["uv.lock"]),
        (b" M my app/openapi.json\0", []),
        (b" M .github/workflows/ci.yml\0", [".github/workflows/ci.yml"]),
        (b" M docs/my file.md\0 M pyproject.toml\0", ["pyproject.toml"]),
    ],
)
def test_find_protected_from_porcelain_z(raw: bytes, expected: list[str]) -> None:
    assert post_fix.find_protected_from_porcelain_z(raw) == expected


def test_main_check_protected_reads_stdin_buffer(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_stdin = type("FakeStdin", (), {"buffer": io.BytesIO(b"R  safe.md\0CLAUDE.md\0")})()
    monkeypatch.setattr(sys, "stdin", fake_stdin)

    assert post_fix.main(["--check-protected"]) == 0
    assert capsys.readouterr().out.strip() == "CLAUDE.md"
