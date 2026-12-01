"""実APIを使用せず、実験前の架空ケースと参照定義の整合性を検査する。"""
import json
from pathlib import Path

import pytest

from backend.app.models import SchemaDefinition, SurveyCreate


CASE_PATH = Path(__file__).resolve().parents[2] / "evaluation" / "cases" / "tourism_v1.json"
DATA = json.loads(CASE_PATH.read_text(encoding="utf-8"))


def test_dataset_is_explicitly_synthetic_and_has_fixed_scope():
    assert DATA["dataset_id"] == "tourism_v1"
    assert DATA["provenance"] == "manually_authored_synthetic"
    assert len(DATA["cases"]) == 10
    assert [case["id"] for case in DATA["cases"]] == [f"T{i:02}" for i in range(1, 11)]
    assert sum(len(case["user_turns"]) for case in DATA["cases"]) == 18
    assert sum(case["expected"]["expected_count"] for case in DATA["cases"]) == 13
    SurveyCreate.model_validate(DATA["survey"])
    schema = SchemaDefinition.model_validate(DATA["reference_schema"])
    assert schema.categories == ["景観", "清掃", "騒音", "案内", "その他"]
    assert schema.fields[0].id == "opinion"
    assert schema.fields[0].required is False


@pytest.mark.parametrize("case", DATA["cases"], ids=lambda case: case["id"])
def test_case_reference_quotes_ids_and_locations_are_grounded(case):
    turns = {turn["id"]: turn for turn in case["user_turns"]}
    assert len(turns) == len(case["user_turns"])
    assert [turn["id"] for turn in case["user_turns"]] == [
        f"u{i}" for i in range(1, len(turns) + 1)
    ]
    assert all(turn["text"].strip() for turn in turns.values())
    expected = case["expected"]
    assert expected["expected_count"] == len(expected["opinions"])
    assert len({opinion["id"] for opinion in expected["opinions"]}) == len(expected["opinions"])
    assert expected["forbidden_claims"]
    assert expected["case_notes"]
    for turn in turns.values():
        expectation = turn["dialogue_expectation"]
        assert expectation["follow_up"] in {"required", "optional", "avoid"}
        assert expectation["target"] in {"location", "contradiction", "detail", "none"}
        assert expectation["rubric"].strip()
        if expectation["follow_up"] == "avoid":
            assert expectation["target"] == "none"
        if expectation["follow_up"] == "required":
            assert expectation["target"] != "none"
    for opinion in expected["opinions"]:
        assert opinion["item_id"] == "opinion"
        assert opinion["category"] in DATA["reference_schema"]["categories"]
        assert opinion["sentiment"] in {"positive", "negative", "neutral", "mixed"}
        assert opinion["summary"].strip()
        assert opinion["required_evidence"]
        for evidence in opinion["required_evidence"]:
            assert evidence["turn_id"] in turns
            assert evidence["quote"].strip()
            assert evidence["quote"] in turns[evidence["turn_id"]]["text"]
        if opinion["location"] is not None:
            assert any(opinion["location"] in turn["text"] for turn in turns.values())
        assert set(opinion["confirmation_kinds"]) <= {
            "location", "contradiction", "detail", "classification", "uncertainty"
        }
        assert len(set(opinion["confirmation_kinds"])) == len(opinion["confirmation_kinds"])
        if opinion["confirmation_kinds"]:
            assert opinion["confirmation_notes"]
        if opinion["suggested_category"] is not None:
            assert opinion["category"] == "その他"
            assert "classification" in opinion["confirmation_kinds"]


def test_negative_controls_and_cross_turn_cases_retain_their_distinctions():
    cases = {case["id"]: case for case in DATA["cases"]}
    for case_id in ("T06", "T08"):
        assert cases[case_id]["expected"]["opinions"] == []
        assert cases[case_id]["user_turns"][-1]["dialogue_expectation"]["follow_up"] == "avoid"
    correction = cases["T02"]["expected"]["opinions"][0]
    unresolved = cases["T05"]["expected"]["opinions"][0]
    assert len(correction["required_evidence"]) == len(unresolved["required_evidence"]) == 2
    assert "contradiction" not in correction["confirmation_kinds"]
    assert "contradiction" in unresolved["confirmation_kinds"]
    assert unresolved["sentiment"] == "mixed"
    assert cases["T03"]["expected"]["opinions"][0]["location"] is None
    assert cases["T07"]["expected"]["opinions"][0]["location"] == "入口の案内板"


def test_dialogue_rubric_contains_required_optional_and_avoid_conditions():
    conditions = [
        turn["dialogue_expectation"]["follow_up"]
        for case in DATA["cases"] for turn in case["user_turns"]
    ]
    assert {"required", "optional", "avoid"} == set(conditions)
    assert conditions.count("required") == 4
    assert conditions.count("optional") == 5
    assert conditions.count("avoid") == 9
