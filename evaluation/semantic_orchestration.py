"""Compare the fixed baseline and an Embedding-only shortlist on fictional voices."""

import argparse
import json
import math
from pathlib import Path
from time import perf_counter

from backend.app.retrieval import OllamaEmbeddings, normalized
from backend.app.semantic_topics import DECISION_MIN_COSINE, DECISION_OPTIONS, MIN_COSINE, MIN_MARGIN, _compatible


CASE = Path(__file__).with_name("cases") / "semantic_orchestration.json"


def evaluate(encoder, cases):
    def observations(case):
        return [case["incoming"], *(row for item in case["options"] for row in item["observations"])]

    def view(row):
        return {**row, "conversation_id": row["id"], "evidence": [{"quote": quote} for quote in row["quotes"]]}

    def choose(ranked):
        return (ranked[0][0] if ranked and ranked[0][1] >= ranked[0][2]
                and (len(ranked) == 1 or ranked[0][1] - ranked[1][1] >= MIN_MARGIN) else None)

    texts = list(dict.fromkeys(row["summary"] for case in cases for row in observations(case)))
    started = perf_counter()
    outputs = encoder.embed(["task: sentence similarity | query: " + normalized(value) for value in texts], background=True)
    elapsed_ms = round((perf_counter() - started) * 1000, 1)
    vectors = dict(zip(texts, outputs, strict=True))
    results = []
    for case in cases:
        incoming = case["incoming"]
        ranked = []
        baseline = []
        for item in case["options"]:
            rows = item["observations"]
            score = min(math.sumprod(vectors[incoming["summary"]], vectors[other["summary"]]) for other in rows)
            ranked.append((item["id"], score, MIN_COSINE))
            gates = [_compatible(view(incoming), view(other)) for other in rows]
            if all(gates):
                baseline.append((item["id"], score, gates[0][0]))
        ranked.sort(key=lambda row: (-row[1], row[0]))
        baseline.sort(key=lambda row: (-row[1], row[0]))
        results.append({"case": case["id"], "expected_targets": [row["target_id"] for row in case["expected"]],
                        "baseline": choose(baseline), "embedding_only": choose(ranked),
                        "shortlist": [option for option, score, _ in ranked[:DECISION_OPTIONS] if score >= DECISION_MIN_COSINE],
                        "cosines": {option: round(score, 4) for option, score, _ in ranked}})
    return {"model": encoder.identity()[0], "dimensions": encoder.dimensions, "examples_embedded": len(texts),
            "embedding_batch_ms": elapsed_ms, "cases": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--embedding-port", type=int, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if ".local" not in args.output.resolve().parts or args.output.exists():
        parser.error("Use a fresh private .local output file.")
    cases = json.loads(CASE.read_text(encoding="utf-8"))["cases"]
    result = evaluate(OllamaEmbeddings("embeddinggemma:latest", args.embedding_port, 5), cases)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as stream:
        stream.write(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(result, ensure_ascii=True))


if __name__ == "__main__":
    main()
