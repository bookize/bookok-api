import importlib.util
import json
import re
import shutil
import subprocess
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


def _load_workflow(name: str) -> dict:
    return yaml.safe_load(
        (Path(__file__).parents[1] / f".github/workflows/{name}").read_text(encoding="utf-8")
    )


def test_ci_workflow_separates_label_events_and_short_circuits_empty_incremental() -> None:
    ci = _load_workflow("ci.yml")
    pr_types = ci[True]["pull_request"]["types"]
    assert "labeled" not in pr_types
    assert "unlabeled" not in pr_types

    ai_review = ci["jobs"]["ai-review"]
    assert "has_autofix" in ai_review["outputs"]
    assert "has_no_automerge" in ai_review["outputs"]

    steps = {s["name"]: s for s in ai_review["steps"] if "name" in s}
    status_run = steps["Post or update temporary reviewing comment"]["run"]
    assert "SKIP_REVIEW=already_reviewed" in status_run
    assert "PREV_SUMMARY_VALID" in status_run

    ctx_run = steps["Prepare review context"]["run"]
    assert "SKIP_REVIEW=empty_incremental" in ctx_run
    assert "--carry-forward" in ctx_run
    assert "incremental_trimmed.patch" in ctx_run
    assert ctx_run.index("prior_threads.json") < ctx_run.index("--carry-forward")

    for step_name in (
        "Run Claude Code review (parallel explore)",
        "Prepare verification targets",
        "Run Claude Code cross-verification",
        "Build review payloads",
        "Post review threads",
    ):
        assert "env.SKIP_REVIEW == ''" in str(steps[step_name].get("if", "")), step_name

    for step_name in ("Update summary comment on success", "Update summary comment on failure"):
        assert "env.SKIP_REVIEW != 'already_reviewed'" in str(steps[step_name].get("if", "")), (
            step_name
        )

    assert '--model "${CLAUDE_MODEL}"' in steps["Build review payloads"]["run"]
    expose_run = steps["Expose review result"]["run"]
    assert "already_reviewed" in expose_run
    assert "prior_threads.json" in expose_run
    assert "has_autofix" in expose_run
    assert "has_no_automerge" in expose_run

    auto_fix_job = ci["jobs"]["auto-fix"]
    assert auto_fix_job["uses"] == "./.github/workflows/pr-auto-fix.yml"
    assert auto_fix_job["with"]["require_reviewed_sha_check"] is False
    assert "needs.ai-review.outputs.has_autofix == 'true'" in auto_fix_job["if"]
    assert "needs.ai-review.outputs.has_no_automerge != 'true'" in ci["jobs"]["auto-merge"]["if"]

    label_wf = _load_workflow("pr-label-actions.yml")
    assert set(label_wf[True]["pull_request"]["types"]) == {"labeled", "unlabeled"}
    assert label_wf["jobs"]["auto-fix"]["uses"] == "./.github/workflows/pr-auto-fix.yml"
    assert label_wf["jobs"]["auto-fix"]["with"]["require_reviewed_sha_check"] is True
    assert "github.event.label.name == 'autofix'" in label_wf["jobs"]["auto-fix"]["if"]
    assert "github.event.label.name == 'no-automerge'" in label_wf["jobs"]["auto-merge"]["if"]
    assert label_wf["jobs"]["auto-merge"]["permissions"]["checks"] == "read"
    label_merge_steps = {
        s["name"]: s for s in label_wf["jobs"]["auto-merge"]["steps"] if "name" in s
    }
    assert (
        label_merge_steps["Verify required CI checks passed"]["env"]["GH_TOKEN"]
        == "${{ github.token }}"
    )


def test_ci_workflow_cross_verification_prompt_includes_scope_and_truncation_notes() -> None:
    ci = _load_workflow("ci.yml")
    steps = {s["name"]: s for s in ci["jobs"]["ai-review"]["steps"] if "name" in s}
    verify_prompt = steps["Run Claude Code cross-verification"]["with"]["prompt"]
    assert "${{ steps.ctx.outputs.scope_note }}" in verify_prompt
    assert "${{ steps.ctx.outputs.truncated_note }}" in verify_prompt


@pytest.mark.parametrize(
    "workflow_name",
    ["ci.yml", "pr-auto-fix.yml", "claude-code-review.yml"],
)
def test_claude_workflows_centralize_opus_5_6_model_and_effort(workflow_name: str) -> None:
    wf_text = (Path(__file__).parents[1] / f".github/workflows/{workflow_name}").read_text(
        encoding="utf-8"
    )
    wf = yaml.safe_load(wf_text)
    assert "claude-opus-5-5" not in wf_text
    assert wf["env"]["CLAUDE_MODEL"] == "${{ vars.CLAUDE_MODEL || 'claude-opus-5-6' }}"
    assert wf["env"]["CLAUDE_EFFORT"] == "${{ vars.CLAUDE_EFFORT || 'medium' }}"

    claude_steps = [
        step
        for job in wf["jobs"].values()
        for step in job.get("steps", [])
        if step.get("uses") == "anthropics/claude-code-action@v1"
    ]
    assert claude_steps
    for step in claude_steps:
        args = step["with"]["claude_args"]
        assert "--model ${{ env.CLAUDE_MODEL }}" in args
        assert "--effort ${{ env.CLAUDE_EFFORT }}" in args


def test_ci_and_assistant_workflows_preserve_runtime_safety_guards() -> None:
    ci = _load_workflow("ci.yml")
    review_steps = {s["name"]: s for s in ci["jobs"]["ai-review"]["steps"] if "name" in s}
    explore = review_steps["Run Claude Code review (parallel explore)"]
    assert explore["env"]["CLAUDE_CODE_DISABLE_BACKGROUND_TASKS"] == "1"
    assert '"CLAUDE_CODE_DISABLE_BACKGROUND_TASKS":"1"' in explore["with"]["settings"]

    auto_fix = _load_workflow("pr-auto-fix.yml")
    fix_steps = {s["name"]: s for s in auto_fix["jobs"]["auto-fix"]["steps"] if "name" in s}
    assert "post_fix.py --check-protected" in fix_steps["Verify, commit and push"]["run"]
    assert "awk '{print $NF}'" not in fix_steps["Verify, commit and push"]["run"]

    assistant = _load_workflow("claude-code-review.yml")
    assistant_steps = {s["name"]: s for s in assistant["jobs"]["claude"]["steps"] if "name" in s}
    assert assistant_steps["Reject fork PRs"]["id"] == "pr-check"
    assert '"OPEN"' in assistant_steps["Reject fork PRs"]["run"]
    assert "state" in assistant_steps["Reject fork PRs"]["run"]
    assert (
        assistant_steps["Checkout repository"]["with"]["ref"]
        == "${{ steps.pr-check.outputs.head_ref }}"
    )


def test_label_actions_check_runs_jq_filter() -> None:
    label_wf = _load_workflow("pr-label-actions.yml")
    steps = {s["name"]: s for s in label_wf["jobs"]["auto-merge"]["steps"] if "name" in s}
    run_script = steps["Verify required CI checks passed"]["run"]
    match = re.search(r"jq -sr '\s*(.*?)\s*'", run_script, re.DOTALL)
    assert match is not None
    jq_filter = match.group(1)
    assert ". as $runs" in jq_filter

    jq_bin = shutil.which("jq")
    if jq_bin is None:
        return

    def _eval(runs: list[dict]) -> str:
        payload = "\n".join(json.dumps(r) for r in runs)
        proc = subprocess.run(  # noqa: S603
            [jq_bin, "-sr", jq_filter],
            input=payload,
            text=True,
            capture_output=True,
            check=True,
        )
        return proc.stdout.strip()

    assert (
        _eval(
            [
                {"id": 1, "name": "static-check", "status": "completed", "conclusion": "failure"},
                {"id": 2, "name": "static-check", "status": "completed", "conclusion": "success"},
                {"id": 3, "name": "test", "status": "completed", "conclusion": "success"},
                {"id": 4, "name": "ai-review", "status": "completed", "conclusion": "success"},
            ]
        )
        == "true"
    )
    assert (
        _eval(
            [
                {"id": 1, "name": "static-check", "status": "completed", "conclusion": "success"},
                {"id": 2, "name": "test", "status": "completed", "conclusion": "success"},
                {"id": 3, "name": "ai-review", "status": "completed", "conclusion": "success"},
                {"id": 4, "name": "ai-review", "status": "in_progress", "conclusion": None},
            ]
        )
        == "false"
    )
    assert _eval([]) == "false"
