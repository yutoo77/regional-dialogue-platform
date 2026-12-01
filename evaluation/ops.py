"""Repeatable offline observability scenarios and a comparison for fixed case IDs."""
import argparse
from collections import Counter
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
from statistics import median
import subprocess
from tempfile import TemporaryDirectory
from unittest.mock import patch

from .applied_ai import FixedEmbeddings, block_network


ROOT = Path(__file__).resolve().parents[1]
VERSION = "rdp-ops-1"
FIXTURE = {
    "empty-collection": {"split": "tuning", "question": "休憩室はどこですか？", "source": None, "expected": "held"},
    "expired-collection": {"split": "holdout", "question": "休憩室はどこですか？", "source": "expired", "expected": "held"},
    "unrelated-current": {"split": "holdout", "question": "休憩室はどこですか？", "source": "unrelated", "expected": "held"},
    "answerable": {"split": "holdout", "question": "休憩室はどこですか？", "source": "restroom", "expected": "verified"},
}
ASSESSMENT_LIMITS = {"empty-collection": 0, "expired-collection": 0, "unrelated-current": 2, "answerable": 1}


def digest(content):
    return sha256(json.dumps(content, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


@contextmanager
def offline_tracing():
    previous = os.environ.get("RDP_OPS_ENABLED")
    os.environ["RDP_OPS_ENABLED"] = "true"
    try:
        with patch("httpx.post", block_network):
            yield
    finally:
        if previous is None:
            os.environ.pop("RDP_OPS_ENABLED", None)
        else:
            os.environ["RDP_OPS_ENABLED"] = previous


def run_isolated(scenario, *args):
    from backend.app.store import Store

    with TemporaryDirectory() as temp, offline_tracing():
        return scenario(Store(Path(temp) / "fictional.sqlite3"), *args)


def run_metadata():
    from backend.app.providers import TASK_PROMPT_VERSIONS

    code = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()
    files = sorted((ROOT / "backend/app").glob("*.py"))
    return {"code_base": code,
            "backend_digest": digest({file.name: sha256(file.read_text(encoding="utf8").encode()).hexdigest() for file in files}),
            "prompt_versions": TASK_PROMPT_VERSIONS, "search": "agentic", "model": "scripted demo", "external_calls": 0,
            "external_cost_usd": 0, "evidence": "offline_fixture", "human_review": "not_run"}


def scenario(case):
    from backend.app.providers import DemoProvider
    from backend.app.retrieval import HybridRetriever
    from backend.app.service import Service
    from backend.app.store import Store
    from backend.app.telemetry import subject_id, metrics

    class Fixture(DemoProvider):
        def __init__(self):
            self.assessments = 0

        def assess_knowledge(self, payload):
            self.assessments += 1
            for hit in payload["passages"]:
                if "休憩室は東入口にあります。" in hit["excerpt"]:
                    return {"action": "sufficient", "evidence": [{"chunk_id": hit["chunk_id"],
                            "quote": "休憩室は東入口にあります。"}], "retry_query": "", "retry_method": "keyword"}
            if payload["remaining_searches"]:
                return {"action": "retry", "retry_query": "東入口の休憩室", "retry_method": "keyword", "evidence": []}
            return {"action": "insufficient", "retry_query": "", "retry_method": "keyword", "evidence": []}

    with TemporaryDirectory() as temp:
        store = Store(Path(temp) / "fictional.sqlite3")
        service = Service(store, Fixture(), knowledge_retriever=HybridRetriever(FixedEmbeddings()), agentic_rag=True)
        project = service.start_project({"title": "架空の展示館", "purpose": "施設案内と感想"})
        facility = project["facility_id"]
        if case["source"]:
            begin, end = ("2000-01-01", "2001-01-01") if case["source"] == "expired" else ("2000-01-01", None)
            service.knowledge.create({"facility_id": facility, "title": "施設案内", "status": "active", "effective_from": begin,
                "effective_to": end, "source_type": "fictional", "fictional": True,
                "content": "工作室では折り紙を配っています。" if case["source"] == "unrelated" else "休憩室は東入口にあります。"})
        conversation = service.create_conversation(project["id"])["id"]
        service.add_message(conversation, "展示の模型が面白かったです。")
        answer = service.add_message(conversation, case["question"])["messages"][-1]
        closed = service.close(conversation)
        service.run_job(closed["processing_job_id"])
        if service.knowledge.retriever._warm_thread:
            service.knowledge.retriever._warm_thread.join(timeout=3)
        rows = service.ops.rows(facility, subject=subject_id(conversation))
        stages = Counter(row["name"] for row in rows)
        result = answer.get("knowledge_retrieval", {})
        return {"expected": case["expected"], "observed": result.get("answer_status"),
                "reason": result.get("fallback_reason"), "searches": result.get("retrieval_attempts", 0),
                "substituted_assessments": service.provider.assessments, "observed_stages": dict(stages),
                "reply_ms": next((row["duration_ms"] for row in rows if row["name"] == "turn.reply"), None),
                "job_linked": any(row["name"] == "worker.job" and row["parent_id"] for row in rows),
                "stage_metrics": metrics(rows)}


def run(case_ids=None, repeats=5):
    chosen = case_ids or list(FIXTURE)
    metadata = run_metadata()
    with offline_tracing():
        rows = []
        for case_id in chosen:
            observations = [scenario(FIXTURE[case_id]) for _ in range(repeats)]
            rows.append({"id": case_id, "split": FIXTURE[case_id]["split"], "runs": observations,
                         "median_reply_ms": median(row["reply_ms"] for row in observations),
                         "passed": all(row["expected"] == row["observed"] and row["job_linked"] for row in observations)})
    return {**metadata, "version": VERSION, "fixture_digest": digest(FIXTURE), "cases": rows}


def compare(before, after, *, vary=()):
    for key in ("version", "fixture_digest", "evidence"):
        if before[key] != after[key]:
            raise ValueError(f"Incompatible evaluation field: {key}")
    changes = {}
    for key in ("search", "model", "prompt_versions"):
        if key not in before or key not in after:
            raise ValueError(f"Missing evaluation field: {key}")
        if before[key] != after[key]:
            if key not in vary:
                raise ValueError(f"Evaluation field changed without --vary: {key}")
            changes[key] = {"before": before[key], "after": after[key]}
    baseline = {item["id"]: item for item in before["cases"]}
    candidate = {item["id"]: item for item in after["cases"]}
    if baseline.keys() != candidate.keys():
        raise ValueError("Evaluation case sets differ")
    return [{"id": case, "split": current["split"], "before_passed": baseline[case]["passed"], "after_passed": current["passed"],
             "before_assessments": median(row["substituted_assessments"] for row in baseline[case]["runs"]),
             "after_assessments": median(row["substituted_assessments"] for row in current["runs"]),
             "before_ms": baseline[case]["median_reply_ms"], "after_ms": current["median_reply_ms"],
             **({"condition_changes": changes} if changes else {})}
            for case, current in candidate.items()]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    execute = commands.add_parser("run")
    execute.add_argument("--case", action="append", choices=FIXTURE)
    execute.add_argument("--repeats", type=int, default=5, choices=range(1, 21), metavar="1..20")
    execute.add_argument("--output", type=Path, required=True)
    execute.add_argument("--guard", action="store_true", help="Also enforce the post-optimization assessment limits")
    diff = commands.add_parser("compare")
    diff.add_argument("before", type=Path)
    diff.add_argument("after", type=Path)
    diff.add_argument("--vary", action="append", choices=("search", "model", "prompt_versions"), default=[])
    args = parser.parse_args()
    if args.command == "compare":
        print(json.dumps(compare(json.loads(args.before.read_text(encoding="utf8")),
                                 json.loads(args.after.read_text(encoding="utf8")), vary=args.vary), indent=2))
        return
    report = run(args.case, args.repeats)
    with args.output.open("x", encoding="utf8") as file:
        json.dump(report, file, ensure_ascii=False, indent=2)
    print(json.dumps([{key: row[key] for key in ("id", "passed", "median_reply_ms")} for row in report["cases"]], indent=2))
    if any(not row["passed"] for row in report["cases"]):
        raise SystemExit(1)
    if args.guard:
        for row in report["cases"]:
            if any(run["substituted_assessments"] > ASSESSMENT_LIMITS[row["id"]] for run in row["runs"]):
                raise SystemExit(f"Assessment regression in {row['id']}")


if __name__ == "__main__":
    main()
