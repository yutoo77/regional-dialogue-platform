"""Literal checks and explicitly labelled reference proxies; never semantic truth."""
from __future__ import annotations


SEMANTIC_FIELDS = ("extraction_omissions", "misclassifications", "unsupported_completions", "confirmation_handling_errors",
                   "spurious_extractions", "duplicate_extractions", "evidence_support_errors")


def evidence_covers(gold, candidate, turn_map):
    for expected in gold["required_evidence"]:
        actual_id = turn_map.get(expected["turn_id"])
        if not any(e["message_id"] == actual_id and expected["quote"] in e["quote"] for e in candidate["evidence"]):
            return False
    return True


def align_by_evidence(gold, candidates, turn_map):
    """Maximum-cardinality matching on quotation coverage, not semantic equivalence."""
    edges = {index: [i for i, candidate in enumerate(candidates) if evidence_covers(opinion, candidate, turn_map)] for index, opinion in enumerate(gold)}
    matched_candidate = {}

    def augment(gold_index, seen):
        for candidate_index in edges[gold_index]:
            if candidate_index in seen:
                continue
            seen.add(candidate_index)
            if candidate_index not in matched_candidate or augment(matched_candidate[candidate_index], seen):
                matched_candidate[candidate_index] = gold_index
                return True
        return False

    for gold_index in edges:
        augment(gold_index, set())
    return sorted((gold_index, candidate_index) for candidate_index, gold_index in matched_candidate.items()), edges


def evaluate_case(case, conversation, turn_map):
    candidates = conversation["candidates"]
    messages = {m["id"]: m for m in conversation["messages"]}
    quotes = [e for candidate in candidates for e in candidate["evidence"]]
    invalid_quotes = [e for e in quotes if e["message_id"] not in messages or messages[e["message_id"]]["role"] != "user" or not e["quote"].strip() or e["quote"] not in messages[e["message_id"]]["text"]]
    gold = case["expected"]["opinions"]
    pairs, edges = align_by_evidence(gold, candidates, turn_map)
    category_errors, location_errors, confirmation_omissions = [], [], []
    for gold_index, candidate_index in pairs:
        expected, candidate = gold[gold_index], candidates[candidate_index]
        if expected["category"] != candidate["category"]:
            category_errors.append({"expected_id": expected["id"], "candidate_id": candidate["id"], "expected": expected["category"], "actual": candidate["category"]})
        if expected["location"] != candidate["location"]:
            location_errors.append({"expected_id": expected["id"], "candidate_id": candidate["id"], "expected": expected["location"], "actual": candidate["location"]})
        actual_kinds = {point["kind"] for point in candidate.get("confirmation_points", [])}
        for kind in set(expected["confirmation_kinds"]) - actual_kinds:
            confirmation_omissions.append({"expected_id": expected["id"], "candidate_id": candidate["id"], "kind": kind})
    return {
        "scope": "literal_checks_and_evidence_alignment_proxies_only",
        "expected_opinions": len(gold), "observed_candidates": len(candidates),
        "evidence_references": len(quotes), "invalid_evidence_references": len(invalid_quotes),
        "candidate_validation_issue_count": sum(len(c.get("validation_issues", [])) for c in candidates),
        "expected_with_covered_evidence_proxy": len(pairs),
        "expected_without_covered_evidence_proxy": len(gold) - len(pairs),
        "candidates_without_reference_evidence_proxy": len(candidates) - len(pairs),
        "classification_mismatches_proxy": category_errors,
        "location_mismatches_proxy": location_errors,
        "missing_confirmation_kinds_proxy": confirmation_omissions,
        "ambiguous_alignment": any(len(indices) > 1 for indices in edges.values()) or any(sum(i in indices for indices in edges.values()) > 1 for i in range(len(candidates))),
        "alignment_proxy": [{"expected_id": gold[g]["id"], "candidate_id": candidates[c]["id"]} for g, c in pairs],
        "semantic_metrics": {key: None for key in SEMANTIC_FIELDS},
        "semantic_status": "pending_manual_review",
        "limits": "引用の被覆・分類文字列・場所文字列の比較は、意味の同等性や推測の有無を判定しません。",
    }


def review_template(case, conversation, turn_map, auto_metrics, *, origin):
    user_messages = [m for m in conversation["messages"] if m["role"] == "user"]
    dialogue = []
    for turn, message in zip(case["user_turns"], user_messages):
        position = next(i for i, m in enumerate(conversation["messages"]) if m["id"] == message["id"])
        reply = conversation["messages"][position + 1] if position + 1 < len(conversation["messages"]) else None
        dialogue.append({"turn_id": turn["id"], "expectation": turn["dialogue_expectation"], "actual_reply": reply["text"] if reply else None,
                         "judgment": None, "reason": "", "status": "pending_manual_review"})
    return {
        "case_id": case["id"], "title": case["title"], "origin": origin,
        "reviewer_kind": None, "reviewer_id": None, "reviewed_at": None,
        "status": "pending_manual_review" if origin == "llm" else "not_applicable_rehearsal",
        "conversation_id": conversation["id"], "turn_to_message_id": turn_map,
        "expected": case["expected"], "actual_candidates": conversation["candidates"],
        "automatic_checks": auto_metrics, "semantic_metrics": {key: None for key in SEMANTIC_FIELDS},
        "gold_to_candidate_mapping": [], "findings": [], "dialogue": dialogue,
        "instructions": "漏れ・誤分類・推測補完・確認事項を原文に照らして記録。自然さ・誘導・不要な質問も別々に判断する。未記入を0件として扱わない。",
    }
