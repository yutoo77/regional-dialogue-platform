"""Codex preparation commands. `run` alone may start a generation process."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from evaluation.protocol import EvaluationError, read_json, write_json

from .core import DEFAULT_CONFIG, CodexEvaluationError, plan, prepare, verify_prepared, prepared_hash
from .execution import report, run


def parser():
    p = argparse.ArgumentParser(description="Codex CLIによる抽出評価。通常の準備では生成しません。")
    sub = p.add_subparsers(dest="command", required=True)
    item = sub.add_parser("inspect")
    item.add_argument("--executable")
    item.add_argument("--output", type=Path)
    item = sub.add_parser("report")
    item.add_argument("--prepared", type=Path, required=True)
    item = sub.add_parser("plan")
    item.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    item = sub.add_parser("prepare")
    item.add_argument("--output", type=Path, required=True)
    item.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    item.add_argument("--executable")
    item = sub.add_parser("verify")
    item.add_argument("--prepared", type=Path, required=True)
    item = sub.add_parser("run")
    item.add_argument("--prepared", type=Path, required=True)
    item.add_argument("--confirmation", type=Path, required=True)
    item.add_argument("--executable")
    return p


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    args = parser().parse_args(argv)
    try:
        if args.command == "inspect":
            from .probes import probe_cli, read_usage
            cli = probe_cli(args.executable)
            result = {"cli": cli, "usage": read_usage(cli.get("executable")), "generation_invocations": 0}
            if args.output:
                if args.output.exists():
                    raise CodexEvaluationError("既存の検査記録を上書きしません")
                write_json(args.output, result)
        elif args.command == "plan":
            result = plan(args.config)
        elif args.command == "prepare":
            result = prepare(args.output, args.config, executable=args.executable)
        elif args.command == "verify":
            frozen = verify_prepared(args.prepared)
            result = {"status": "verified", "prepared_sha256": prepared_hash(frozen), "generation_invocations": 0}
        elif args.command == "report":
            verify_prepared(args.prepared)
            result = report(args.prepared)
        else:
            state = run(args.prepared, args.confirmation, executable=args.executable)
            result = {"status": state["status"], "origin": state["origin"], "live_invocations": state["live_invocations"],
                      "completed_cases": state["completed_cases"], "semantic_quality": state["semantic_quality"]}
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
        return 1 if result.get("status", "").startswith("stopped") else 0
    except (CodexEvaluationError, EvaluationError, KeyError, TypeError, OSError) as error:
        message = str(error) if isinstance(error, (CodexEvaluationError, EvaluationError)) else "入力・記録・CLI環境を確認してください"
        print(json.dumps({"status": "blocked_before_generation" if args.command != "run" else "blocked_or_stopped",
                          "detail": message}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
