"""AI 리뷰 후보 사전 필터링과 교차 검증 결과 병합을 수행한다.

usage:
  verify_review.py prepare <context_dir>
  verify_review.py apply <context_dir> [--threshold 80]

prepare 입력: candidates.json, prior_threads.json(선택)
prepare 출력:
- verify_targets.json: low·빈 항목·중복 key를 제거한 교차 검증 대상 후보 목록
- verify_count: 검증 대상 건수 (0이면 result.json·verify_stats.json도 함께 기록)

apply 입력: candidates.json, verify_targets.json, verify_result.json
apply 출력:
- result.json: verdict == "keep" 이고 confidence >= threshold 인 항목만 남긴 최종 결과
- verify_stats.json: {"candidates", "kept", "dropped_fp"}
"""

import argparse
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any


def _load_normalize_key():
    spec = importlib.util.spec_from_file_location(
        "post_review", Path(__file__).with_name("post_review.py")
    )
    if spec is None or spec.loader is None:
        raise RuntimeError("post_review.py를 불러올 수 없습니다.")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.normalize_key


_normalize_key = _load_normalize_key()


def _parse_confidence(raw: object) -> int | None:
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw
    if isinstance(raw, float):
        return int(raw)
    if isinstance(raw, str) and raw.strip().isdigit():
        return int(raw.strip())
    return None


def prepare(ctx: Path) -> int:
    candidates: dict[str, Any] = json.loads((ctx / "candidates.json").read_text(encoding="utf-8"))
    prior_path = ctx / "prior_threads.json"
    prior: list[dict[str, Any]] = (
        json.loads(prior_path.read_text(encoding="utf-8")) if prior_path.exists() else []
    )
    prior_keys = {str(t["key"]) for t in prior if isinstance(t, dict) and t.get("key")}

    targets: list[dict[str, Any]] = []
    seen_keys: set[str] = set()

    for raw in candidates.get("comments") or []:
        if not isinstance(raw, dict):
            continue
        sev = str(raw.get("severity", "")).strip().lower()
        if sev == "low":
            continue
        path = str(raw.get("path") or "").strip()
        title = str(raw.get("title") or "").strip()
        concern = str(raw.get("concern") or "").strip()
        if not path or not (concern or title):
            continue
        key = _normalize_key(raw.get("key"), path, title)
        if key in prior_keys or key in seen_keys:
            continue
        seen_keys.add(key)
        targets.append({**raw, "key": key})

    (ctx / "verify_targets.json").write_text(
        json.dumps(targets, ensure_ascii=False), encoding="utf-8"
    )
    (ctx / "verify_count").write_text(str(len(targets)), encoding="utf-8")

    if not targets:
        final = {"change_summary": candidates.get("change_summary", ""), "comments": []}
        (ctx / "result.json").write_text(json.dumps(final, ensure_ascii=False), encoding="utf-8")
        stats = {"candidates": 0, "kept": 0, "dropped_fp": 0}
        (ctx / "verify_stats.json").write_text(
            json.dumps(stats, ensure_ascii=False), encoding="utf-8"
        )
    return 0


def apply(ctx: Path, threshold: int = 80) -> int:
    candidates: dict[str, Any] = json.loads((ctx / "candidates.json").read_text(encoding="utf-8"))
    targets: list[dict[str, Any]] = json.loads(
        (ctx / "verify_targets.json").read_text(encoding="utf-8")
    )
    verify_result: dict[str, Any] = json.loads(
        (ctx / "verify_result.json").read_text(encoding="utf-8")
    )

    by_key: dict[str, dict[str, Any]] = {}
    for decision in verify_result.get("decisions") or []:
        if not isinstance(decision, dict):
            continue
        raw_key = str(decision.get("key") or "").strip()
        if not raw_key:
            continue
        norm_key = _normalize_key(raw_key, "", "")
        by_key[norm_key] = decision

    kept: list[dict[str, Any]] = []
    dropped_fp = 0

    for target in targets:
        key = str(target["key"])
        decision = by_key.get(key)
        if decision is None:
            print(
                f"::warning::교차 검증 결과에 누락된 후보 '{key}'를 안전하게 유지합니다.",
                file=sys.stderr,
            )
            kept.append(target)
            continue

        verdict = str(decision.get("verdict") or "").strip().lower()
        confidence = _parse_confidence(decision.get("confidence"))
        if verdict == "keep" and confidence is not None and confidence >= threshold:
            kept.append(target)
        else:
            dropped_fp += 1

    final = {"change_summary": candidates.get("change_summary", ""), "comments": kept}
    (ctx / "result.json").write_text(json.dumps(final, ensure_ascii=False), encoding="utf-8")
    stats = {"candidates": len(targets), "kept": len(kept), "dropped_fp": dropped_fp}
    (ctx / "verify_stats.json").write_text(json.dumps(stats, ensure_ascii=False), encoding="utf-8")
    return 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="verify_review.py")
    sub = parser.add_subparsers(dest="command", required=True)

    p_prepare = sub.add_parser("prepare")
    p_prepare.add_argument("context_dir", type=Path)

    p_apply = sub.add_parser("apply")
    p_apply.add_argument("context_dir", type=Path)
    p_apply.add_argument("--threshold", type=int, default=80)

    args = parser.parse_args(argv)
    if args.command == "prepare":
        return prepare(args.context_dir)
    return apply(args.context_dir, threshold=args.threshold)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
