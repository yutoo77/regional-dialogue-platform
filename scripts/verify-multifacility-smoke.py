"""Exercise the two-facility rehearsal over PostgreSQL with provider HTTP intercepted."""
from __future__ import annotations

import argparse
import importlib.util
from json import dumps, loads
import os
from pathlib import Path
import sys

import httpx

spec = importlib.util.spec_from_file_location("live_rehearsal", Path(__file__).with_name("verify-multifacility-live.py"))
live = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = live
spec.loader.exec_module(live)

from backend.app.models import CandidateProposal, DialogueReply, Extraction, SchemaProposal
from backend.app.providers import DemoProvider


def response_for(task, payload):
    if task == "schema":
        exhibit = "展示館" in payload["survey"]["title"]
        return SchemaProposal(
            fields=[{"id": "opinion", "label": "体験"}],
            categories=["展示体験", "解説", "設備", "その他"] if exhibit else ["景色", "案内", "設備", "その他"],
            opening_prompt="来訪時の体験を自由にお話しください。").model_dump()
    if task == "dialogue":
        knowledge = payload.get("knowledge_context", {}).get("results", [])
        return DialogueReply(
            text="（通信差替え試験）お話をありがとうございます。",
            knowledge_source_ids=[knowledge[0]["source_id"]] if knowledge else []).model_dump()
    if task == "extract":
        first = payload["messages"][0]
        quote = first["text"].split("。")[0] + "。"
        candidate = CandidateProposal(
            item_id="opinion", category=payload["schema"]["categories"][0], summary=quote, value=quote,
            kind="appreciation", sentiment="positive", evidence=[{"message_id": first["id"], "quote": quote}])
        return Extraction(candidates=[candidate]).model_dump()
    if task == "summary":
        return DemoProvider().summarize(payload)
    raise live.VerificationError("Unexpected stage in the intercepted request.")


def intercept(url, *, json: dict, **kwargs):
    if url != live.ENDPOINT:
        raise live.VerificationError("Unexpected external endpoint in dry run.")
    payload = loads(json["messages"][-1]["content"])
    task = json["response_format"]["json_schema"]["name"].removeprefix("regional_")
    result = response_for(task, payload)
    return httpx.Response(200, request=httpx.Request("POST", url), json={
        "model": "synthetic-response", "choices": [{
            "finish_reason": "stop", "message": {"content": dumps(result, ensure_ascii=False)},
        }],
    })


def run(work, ledger, dsn, rehearsal=live.ORIGINAL):
    original_reader = live.read_ledger
    baseline = original_reader(ledger)
    reservations = dict(baseline)
    credentials = live.read_json(work / "credentials.json")

    class MemoryAllowance:
        def __init__(self, *args):
            pass

        def reserve(self, context):
            cost = live.reservation_estimate(context["request"], live.ENDPOINT)[2]
            reservations[context["call_id"]] = {"call_id": context["call_id"], "reserved_usd": cost}

        def record_execution(self, *args, **kwargs):
            pass

    # The dedicated process keeps the replacement until exit, including if a
    # background job outlives a failing ASGI test. It also has no usable key.
    httpx.post = intercept
    os.environ["OPENAI_API_KEY"] = "offline-transport-placeholder"
    os.environ.pop("LLM_API_KEY", None)
    for task in live.OUTPUT:
        os.environ.pop(f"LLM_{task.upper()}_API_KEY", None)
    live.RequestAllowance = MemoryAllowance
    live.read_ledger = lambda path: dict(reservations)
    approval = None
    for stage, workflow in (("schema", live.stage_schema), ("dialogue", live.stage_dialogue),
                            ("summary", live.stage_summary)):
        gate = live.RequestGate(work, stage, ledger, dict(reservations), live.stats(baseline)["reserved_usd"], rehearsal)
        os.environ["AI_ENRICHMENT_ENABLED"] = str(stage == "summary").lower()
        app = live.create_app(database_url=dsn, ai_mode="llm", provider=live.provider_for(gate), generation_enabled=True)
        try:
            with live.client(app):
                if stage == "dialogue":
                    workflow(app, credentials, gate, approval)
                else:
                    workflow(app, credentials, gate)
        except live.VerificationError:
            print("Intercepted transport gate:", gate.denied, file=sys.stderr)
            raise
        live.require(len(gate.used) == rehearsal.stages[stage], "Dry run consumed a different number of scheduled operations.")
        if stage == "schema":
            approval = {facility: {"proposal_digest": live.digest(survey["schemas"][0]), "reason": "通信差替え試験用"}
                        for facility, survey in live.schema_results(work).items()}
        print(stage, "passed", len(gate.used), flush=True)
    live.require(original_reader(ledger) == baseline, "Shared ledger changed during the isolated rehearsal.")
    print(f"{sum(rehearsal.stages.values())} intercepted operations; original ledger matched; 0 paid requests.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ledger", type=Path, required=True)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--integrated-audit", action="store_true")
    args = parser.parse_args()
    work, ledger = args.work.resolve(), args.ledger.resolve()
    dsn, dbname = live.dsn_config()
    live.require((live.ROOT / ".local").resolve() in work.parents and dbname.endswith("_dry")
                 and live.read_json(work / "prepared.json")["database"] == dbname,
                 "Use the prepared ignored rehearsal directory and the dedicated _dry database.")
    integrated = dbname in live.AUDIT_DATABASES
    live.require(integrated == args.integrated_audit and (not integrated or dbname == "rdp_multi_20261118_audit_dry"),
                 "Use the matching dedicated plan and its dry database.")
    run(work, ledger, dsn, live.INTEGRATED_AUDIT if integrated else live.ORIGINAL)


if __name__ == "__main__":
    try:
        main()
    except (live.VerificationError, OSError, ValueError) as error:
        message = str(error) if isinstance(error, live.VerificationError) else type(error).__name__
        print(f"Stopped: {message}", file=sys.stderr)
        raise SystemExit(1) from None
