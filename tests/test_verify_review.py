import importlib.util
import json
from pathlib import Path

import pytest
import yaml

_spec = importlib.util.spec_from_file_location(
    "verify_review", Path(__file__).parents[1] / ".github/scripts/verify_review.py"
)
assert _spec is not None
assert _spec.loader is not None
verify_review = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(verify_review)


def _cand(**kw: object) -> dict:
    base = {
        "path": "app/service.py",
        "line": 10,
        "severity": "high",
        "key": "service-bug",
        "title": "버그",
        "intent": "의도",
        "concern": "문제",
        "suggestion": "제안",
    }
    return base | kw


def test_verify_schema_is_valid_json() -> None:
    schema = json.loads(
        (Path(__file__).parents[1] / ".github/scripts/verify_schema.json").read_text(
            encoding="utf-8"
        )
    )
    item = schema["properties"]["decisions"]["items"]
    assert set(item["required"]) == {"key", "verdict", "confidence", "reason"}
    assert item["properties"]["verdict"]["enum"] == ["keep", "drop"]


def test_prepare_filters_low_prior_and_duplicate_keys(tmp_path: Path) -> None:
    candidates = {
        "change_summary": "요약",
        "comments": [
            _cand(key="low-item", severity="low"),
            _cand(key="already-open"),
            _cand(key="fresh-one"),
            _cand(key="fresh-one"),
            _cand(key="empty-body", concern="", title=""),
        ],
    }
    (tmp_path / "candidates.json").write_text(json.dumps(candidates), encoding="utf-8")
    (tmp_path / "prior_threads.json").write_text(
        json.dumps([{"key": "already-open", "isResolved": False}]), encoding="utf-8"
    )

    assert verify_review.main(["prepare", str(tmp_path)]) == 0
    targets = json.loads((tmp_path / "verify_targets.json").read_text(encoding="utf-8"))
    assert [t["key"] for t in targets] == ["fresh-one"]
    assert (tmp_path / "verify_count").read_text(encoding="utf-8") == "1"


def test_prepare_zero_targets_writes_final_result_and_stats(tmp_path: Path) -> None:
    candidates = {"change_summary": "요약", "comments": [_cand(key="dup")]}
    (tmp_path / "candidates.json").write_text(json.dumps(candidates), encoding="utf-8")
    (tmp_path / "prior_threads.json").write_text(
        json.dumps([{"key": "dup", "isResolved": True}]), encoding="utf-8"
    )

    assert verify_review.main(["prepare", str(tmp_path)]) == 0
    assert (tmp_path / "verify_count").read_text(encoding="utf-8") == "0"
    assert json.loads((tmp_path / "result.json").read_text(encoding="utf-8")) == {
        "change_summary": "요약",
        "comments": [],
    }
    assert json.loads((tmp_path / "verify_stats.json").read_text(encoding="utf-8")) == {
        "candidates": 0,
        "kept": 0,
        "dropped_fp": 0,
    }


def test_apply_enforces_threshold_verdict_coercion_and_missing_fallback(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    targets = [
        _cand(key="pass-80"),
        _cand(key="pass-str-85"),
        _cand(key="drop-79"),
        _cand(key="drop-explicit-95"),
        _cand(key="omitted-by-verifier"),
    ]
    (tmp_path / "candidates.json").write_text(
        json.dumps({"change_summary": "요약", "comments": targets}), encoding="utf-8"
    )
    (tmp_path / "verify_targets.json").write_text(json.dumps(targets), encoding="utf-8")
    verify_result = {
        "decisions": [
            {"key": "pass-80", "verdict": "keep", "confidence": 80, "reason": "ok"},
            {"key": "pass-str-85", "verdict": "keep", "confidence": "85", "reason": "ok"},
            {"key": "drop-79", "verdict": "keep", "confidence": 79, "reason": "weak"},
            {
                "key": "drop-explicit-95",
                "verdict": "drop",
                "confidence": 95,
                "reason": "false positive",
            },
        ]
    }
    (tmp_path / "verify_result.json").write_text(json.dumps(verify_result), encoding="utf-8")

    assert verify_review.main(["apply", str(tmp_path)]) == 0
    result = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))
    assert result["change_summary"] == "요약"
    assert [c["key"] for c in result["comments"]] == [
        "pass-80",
        "pass-str-85",
        "omitted-by-verifier",
    ]
    assert json.loads((tmp_path / "verify_stats.json").read_text(encoding="utf-8")) == {
        "candidates": 5,
        "kept": 3,
        "dropped_fp": 2,
    }
    assert "::warning::" in capsys.readouterr().err


def test_ci_workflow_short_circuits_label_events_on_already_reviewed_sha() -> None:
    ci = yaml.safe_load(
        (Path(__file__).parents[1] / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    )
    steps = {s["name"]: s for s in ci["jobs"]["ai-review"]["steps"] if "name" in s}

    status_run = steps["Post or update temporary reviewing comment"]["run"]
    assert "ALREADY_REVIEWED=true" in status_run
    assert "PREV_SHA" in status_run

    for step_name in (
        "Run Claude Code review (parallel explore)",
        "Prepare verification targets",
        "Run Claude Code cross-verification",
        "Build review payloads",
        "Post review threads",
        "Update summary comment on success",
        "Update summary comment on failure",
    ):
        assert "env.ALREADY_REVIEWED != 'true'" in str(steps[step_name].get("if", "")), step_name

    expose_run = steps["Expose review result"]["run"]
    assert "ALREADY_REVIEWED" in expose_run
    assert "prior_threads.json" in expose_run


def test_ci_workflow_cross_verification_prompt_includes_scope_and_truncation_notes() -> None:
    ci = yaml.safe_load(
        (Path(__file__).parents[1] / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    )
    steps = {s["name"]: s for s in ci["jobs"]["ai-review"]["steps"] if "name" in s}
    verify_prompt = steps["Run Claude Code cross-verification"]["with"]["prompt"]
    assert "${{ steps.ctx.outputs.scope_note }}" in verify_prompt
    assert "${{ steps.ctx.outputs.truncated_note }}" in verify_prompt
