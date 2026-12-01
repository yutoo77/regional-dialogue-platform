"""Measure the document reads needed to answer with or without a verified alias."""

import argparse
from collections import Counter
import json
from pathlib import Path
from statistics import median
import time

from .ops import digest, run_isolated, run_metadata


SCENARIOS = {
    "two-facts": ("休憩室はどこにあり、何時まで利用できますか。", ("東入口", "午後4時"), 2),
    "verified-alias": ("星見ラウンジは何時まで使えますか。", ("星見ラウンジ", "午後4時"), 2),
}
PLACE = "休憩室は東入口にあります。"
HOURS = "休憩室は午後4時まで利用できます。"
ALIAS = "星見ラウンジは青波科学館の休憩室の愛称です。"
DOCUMENTS = (("休憩室の場所", PLACE), ("休憩室の利用時間", HOURS), ("星見ラウンジの案内", ALIAS),
             *((f"展示室{index}", f"展示室{index}では折り紙を配っています。") for index in range(1, 17)))


def scenario(store, case):
    from backend.app.providers import DemoProvider
    from backend.app.retrieval import HybridRetriever
    from backend.app.service import Service
    from backend.app.telemetry import subject_id
    from .applied_ai import FixedEmbeddings

    question, facts, citation_count = SCENARIOS[case]
    quotes = (PLACE, HOURS) if case == "two-facts" else (ALIAS, HOURS)

    class Fixture(DemoProvider):
        def assess_knowledge(self, payload):
            evidence = [{"chunk_id": hit["chunk_id"], "quote": quote} for quote in quotes
                        for hit in payload["passages"] if quote in hit["excerpt"]]
            return {"action": "sufficient" if evidence else "insufficient", "evidence": evidence,
                    "retry_query": "", "retry_method": "keyword"}

    retriever = HybridRetriever(FixedEmbeddings())
    service = Service(store, Fixture(), knowledge_retriever=retriever, agentic_rag=True)
    project = service.start_project({"title": "青波科学館", "purpose": "展示案内の確認"})
    facility = project["facility_id"]
    for title, text in DOCUMENTS:
        service.knowledge.create({"facility_id": facility, "title": title, "content": text, "status": "active",
                                  "effective_from": "2000-01-01", "source_type": "fictional", "fictional": True})
    if retriever._warm_thread:
        retriever._warm_thread.join(timeout=5)
    conversation = service.create_conversation(project["id"])["id"]

    counts = Counter()
    get, answer_options = store.get, service.knowledge.answer_options

    def count_get(conn, kind, *args, **kwargs):
        counts[kind] += 1
        return get(conn, kind, *args, **kwargs)

    def instrument(*args, **kwargs):
        store.get = count_get
        start = time.perf_counter()
        try:
            return answer_options(*args, **kwargs)
        finally:
            store.get = get
            counts["elapsed_ms"] = (time.perf_counter() - start) * 1000

    service.knowledge.answer_options = instrument
    answer = service.add_message(conversation, question)["messages"][-1]
    references = answer.get("knowledge_references", [])
    rows = service.ops.rows(facility, subject=subject_id(conversation))
    retrieval = answer.get("knowledge_retrieval", {})
    answer_verified = (retrieval.get("answer_status") == "verified" and len(references) == citation_count
                       and all(value in answer["text"] for value in facts)
                       and {row["excerpt"] for row in references} == set(quotes))
    return {"passed": answer_verified, "answer_mode": retrieval.get("answer_mode"),
            "citations": len(references), "reading_ms": round(counts["elapsed_ms"], 3),
            "version_reads": counts["knowledge_version"], "alias_catalog_spans": sum(
                row["name"] == "rag.alias_catalog" for row in rows)}


def run(repeats):
    metadata = run_metadata()
    results = []
    for case in SCENARIOS:
        runs = [run_isolated(scenario, case) for _ in range(repeats)]
        results.append({"case": case, "runs": runs, "passed": all(row["passed"] for row in runs),
                        "median_ms": median(row["reading_ms"] for row in runs),
                        "median_version_reads": median(row["version_reads"] for row in runs)})
    return {**metadata, "version": "rdp-ops-catalog-1", "fixture_digest": digest((SCENARIOS, DOCUMENTS)), "cases": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, choices=range(1, 21), default=5, metavar="1..20")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--guard", action="store_true")
    args = parser.parse_args()
    report = run(args.repeats)
    with args.output.open("x", encoding="utf-8") as output:
        json.dump(report, output, ensure_ascii=False, indent=2)
    print(json.dumps([{key: row[key] for key in ("case", "passed", "median_ms", "median_version_reads")}
                      for row in report["cases"]], indent=2))
    if not all(row["passed"] for row in report["cases"]):
        raise SystemExit(1)
    if args.guard:
        ordinary = next(case for case in report["cases"] if case["case"] == "two-facts")
        if any(row["version_reads"] > 2 for row in ordinary["runs"]):
            raise SystemExit("Ordinary guidance unnecessarily reread the catalogue")


if __name__ == "__main__":
    main()
