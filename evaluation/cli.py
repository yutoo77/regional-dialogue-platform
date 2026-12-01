"""Evaluation commands; only the explicit `run` subcommand may reach the network."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .freeze import create_manifest, manifest_hash, verify_manifest
from .protocol import DEFAULT_CONFIG, DEFAULT_DATASET, ROOT, EvaluationError, load_config, load_dataset, write_json
from .runner import generate_report, preflight, run_evaluation


def parser():
    result = argparse.ArgumentParser(description="架空の観光地ヒアリング評価。実APIは明示承認後のみ実行します。")
    sub = result.add_subparsers(dest="command", required=True)
    for name in ("preflight", "plan", "freeze", "dry-run", "run"):
        item = sub.add_parser(name)
        item.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
        item.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
        if name in ("freeze", "dry-run", "run"):
            item.add_argument("--output", type=Path, required=True)
        if name in ("preflight", "plan"):
            item.add_argument("--output", type=Path)
        if name == "run":
            item.add_argument("--manifest", type=Path, required=True)
            item.add_argument("--approval", type=Path, required=True)
    item = sub.add_parser("verify")
    item.add_argument("--manifest", type=Path, required=True)
    item.add_argument("--require-committed", action="store_true")
    item = sub.add_parser("report")
    item.add_argument("--run", type=Path, required=True)
    return result


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    args = parser().parse_args(argv)
    try:
        if args.command in ("preflight", "plan", "freeze"):
            checked = preflight(args.config, args.dataset)
            if args.command == "freeze":
                result = create_manifest(args.output, checked["plan"], load_config(args.config), load_dataset(args.dataset))
                result = {"status": "prepared_freeze_requires_commit", "path": str(args.output), "manifest_sha256": result["manifest_sha256"], "files": len(result["manifest"]["protected_files"])}
            else:
                result = checked if args.command == "preflight" else checked["plan"]
                if args.output:
                    if args.output.exists():
                        raise EvaluationError("既存の検証記録を上書きしません。新しい保存先を指定してください")
                    write_json(args.output, result)
        elif args.command == "verify":
            result = verify_manifest(args.manifest, require_committed=args.require_committed)
        elif args.command == "report":
            if not args.run.resolve().is_relative_to((ROOT / ".local/evaluations").resolve()):
                raise EvaluationError("レポート生成の対象は.local/evaluations配下にしてください")
            result = generate_report(args.run)
        else:
            if args.command == "run" and not args.approval.resolve().is_relative_to((ROOT / ".local").resolve()):
                raise EvaluationError("承認記録はGit対象外の.local配下へ保存してください")
            state = run_evaluation(args.output, config_path=args.config, dataset_path=args.dataset,
                                   manifest_path=getattr(args, "manifest", None), approval_path=getattr(args, "approval", None),
                                   rehearsal=args.command == "dry-run")
            result = {"status": state["status"], "origin": state["origin"], "completed_cases": state["completed_cases"], "planned_cases": state["planned_cases"],
                      "attempted_api_calls": state["costs"]["attempted_calls"], "output": str(args.output), "human_review": state["human_review"]}
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if not result.get("status", "").startswith("stopped") else 1
    except (ValueError, KeyError, TypeError, OSError) as error:
        # KeyError/TypeError expose no provider contents, but still avoid value interpolation.
        message = str(error) if isinstance(error, EvaluationError) else "評価入力の形式を確認してください"
        print(json.dumps({"status": "not_run_preflight_stop" if args.command != "run" else "not_run_or_stopped_check_local_records",
                          "detail": message, "api_called_by_this_command": False if args.command != "run" else None}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
