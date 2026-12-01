"""Compare actual dialogue against the previous Context and an unrouted reference."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from backend.app.characters import load_character_profile
from backend.app.prompts import CONTEXT_CONVERSATION_VERSION, FIRST_PERSONA_CONVERSATION_VERSION, REFINED_PERSONA_CONVERSATION_VERSION
from evaluation.orchestration import ROOT, Trial, fixture, guide_cases
from evaluation.stage3_live import isolated_db, require
from evaluation.stage4_fixture import seed


SCENARIOS = {
    "experience": (
        "星を手で動かせたところ、もっと早く見つけていたらずっと触っていたと思います。",
        "しずくちゃんは、時間を忘れるくらい好きなことってありますか？",
        "特にないです。それくらいかな。",
        "そういえば、小さいころ雨音が好きで、よく窓を少し開けて聞いていました。",
    ),
    "concern": (
        "案内板の矢印を見て反対側へ行ってしまいました。歩き直すのが大変で、腰を下ろせる場所があると助かります。",
        "言い方が違いました。見づらかったのは、入口じゃなくて出口の矢印です。",
        "どこまで歩いたかは話したくないです。でも、もう少しここで話したいです。",
        "帰り道の雨音はけっこう好きです。しずくちゃんは雨の日ってどう過ごしたいですか？",
    ),
}
VARIANTS = {"context": CONTEXT_CONVERSATION_VERSION, "character": FIRST_PERSONA_CONVERSATION_VERSION,
            "reference": FIRST_PERSONA_CONVERSATION_VERSION}
MATCHED = ("mixed-with-facility-question", "real-ambiguity", "older-correction-and-boundary")
REQUESTS = len(VARIANTS) * sum(map(len, SCENARIOS.values())) + 2 * len(MATCHED)
GUIDANCE = tuple(("guidance", name, "sol", "medium", "hybrid") for name in ("place", "mixed", "condition", "alias", "missing")) + (
    ("guidance", "alias", "sol", "medium", "agentic-split"),
    ("guidance", "missing", "sol", "medium", "agentic-split"),
)


def execute_guidance(trial, *, premise=False):
    from secrets import token_urlsafe
    from backend.app.pg_store import PostgresStore

    guidance = fixture("orchestration_guidance.json")
    jobs = GUIDANCE
    if premise:
        guidance["questions"].append({"id": "premise", "text": "星見ラウンジって、北口にあるんでしたっけ？"})
        jobs = (("guidance", "premise", "sol", "medium", "agentic-split"),)
    with isolated_db(os.environ["RDP_TEST_DATABASE_URL"]) as dsn:
        store = PostgresStore(dsn)
        try:
            seed(store, guidance, token_urlsafe(24))
            guide_cases(trial, store, guidance, jobs, 11518, split_assessment_effort="low")
        finally:
            store.close()


def execute(trial, *, refined=False):
    case = fixture("conversation_orchestration.json")
    provider = trial.provider("sol", "low")
    profile = load_character_profile(None)
    variants = {"character-refined": REFINED_PERSONA_CONVERSATION_VERSION} if refined else VARIANTS
    scenarios = {"concern": SCENARIOS["concern"]} if refined else SCENARIOS
    matched = ("real-ambiguity",) if refined else MATCHED

    def dialogue(messages, variant):
        if variant == "reference":
            reply = provider.reply(case["survey"], case["schema"], messages, character_profile=profile,
                                   dialogue_prompt_version=variants[variant])
            return {"reply": reply}
        plan = provider.plan_dialogue_turn(case["survey"], case["schema"], messages, profile,
                                           dialogue_prompt_version=variants[variant])
        return {"route": plan["route"], "intentions": plan["intentions"], "question": plan["question"],
                "query": plan["query"], "reply": plan["reply"]}

    for index, (scenario, texts) in enumerate(scenarios.items()):
        order = list(variants)
        for variant in order[index:] + order[:index]:
            messages = [{"role": "assistant", "text": "こんにちは。しずくです。ゆっくりお話ししましょうね。"}]
            for number, text in enumerate(texts, start=1):
                messages.append({"role": "user", "text": text})
                result = trial.run(["conversation", scenario, variant, number],
                                   lambda: {"input": text, **dialogue(messages, variant)})
                if reply := result.get("reply"):
                    messages.append({"role": "assistant", "text": reply["text"], "interaction": reply["interaction"]})
    cases = {entry["id"]: entry for entry in case["matched_turns"]}
    for name in matched:
        entry = cases[name]
        for variant in (("character-refined",) if refined else ("context", "character")):
            trial.run(["matched", name, variant], lambda: {
                "input": entry["messages"][-1]["text"], "expected_route": entry["expected"]["route"],
                **dialogue(entry["messages"], variant),
            })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", action="store_true")
    parser.add_argument("--experiment", choices=("dialogue", "guidance", "refinement", "premise"), default="dialogue")
    parser.add_argument("--folder", type=Path)
    parser.add_argument("--approval", type=Path)
    args = parser.parse_args()
    plans = {"dialogue": {"maximum_requests": REQUESTS, "versions": VARIANTS, "scenario_inputs": SCENARIOS, "matched": MATCHED},
             "guidance": {"maximum_requests": len(GUIDANCE) + 4, "cases": GUIDANCE},
             "premise": {"maximum_requests": 3, "case": "星見ラウンジって、北口にあるんでしたっけ？"},
             "refinement": {"maximum_requests": 5, "version": REFINED_PERSONA_CONVERSATION_VERSION, "inputs": SCENARIOS["concern"],
                            "matched": ["real-ambiguity"]}}
    plan = plans[args.experiment]
    if args.plan:
        print(json.dumps(plan, ensure_ascii=True))
        return
    require(args.folder and args.approval and os.environ.get("OPENAI_API_KEY"),
            "Use a new output directory, recorded approval and official key.")
    for name in tuple(os.environ):
        if name.startswith(("AI_", "LLM_")) or name.upper() in {"HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY"}:
            del os.environ[name]
    os.environ["PYTHON_DOTENV_DISABLED"] = "1"
    folder = args.folder.resolve()
    require(folder.is_relative_to(ROOT / ".local") and args.approval.resolve().is_relative_to(ROOT / ".local"),
            "Both paths must be in the ignored local working directory.")
    approval = json.loads(args.approval.read_text(encoding="utf-8"))
    trial = Trial(folder, approval)
    require(trial.cap - trial.start[0] >= plan["maximum_requests"], "The approved remainder cannot cover the paired experiment.")
    folder.mkdir()
    (folder / "plan.json").write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.experiment in {"guidance", "premise"}:
        execute_guidance(trial, premise=args.experiment == "premise")
    else:
        execute(trial, refined=args.experiment == "refinement")
    print(f"Completed {len(trial.calls)} requests in the {args.experiment} comparison.")


if __name__ == "__main__":
    main()
