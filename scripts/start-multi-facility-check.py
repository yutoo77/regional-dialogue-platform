"""Serve completed multi-facility checks or a bounded, synthetic visitor trial."""
from argparse import ArgumentParser
import os
from pathlib import Path
import sqlite3
import sys
from threading import Lock
from urllib.parse import urlsplit

import uvicorn

ROOT = Path(__file__).resolve().parents[1]
MODEL = "gpt-6.1-sol"
ENDPOINT = "https://api.openai.com/v1"
TRIAL_FIRST_N = 31
TRIAL_LAST_N = 35
TRIAL_TOTAL_BUDGET = 3.91247
TASK_LIMITS = {"dialogue": 2, "extract": 2}


def read_ledger(path):
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as conn:
        return conn.execute("SELECT task, reserved_usd FROM requests ORDER BY rowid").fetchall()


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--database-env", type=Path, required=True)
    parser.add_argument("--assets", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--trial", action="store_true", help="Allow two visitor replies and two extraction requests")
    mode.add_argument("--editor-check", action="store_true", help="Use the trial copy with generation disabled")
    args = parser.parse_args()
    dsn = args.database_env.read_text(encoding="utf-8-sig").strip().removeprefix("RDP_DATABASE_URL=")
    db = urlsplit(dsn)
    expected_db = "/rdp_multi_20261116_user" if args.trial else (
        "/rdp_multi_20261116_trial" if args.editor_check else "/rdp_multi_20261116_live")
    if (db.scheme, db.hostname, db.port, db.path) != ("postgresql", "127.0.0.1", 55434, expected_db):
        parser.error("Only the dedicated loopback multi-facility database can be used.")
    if not (ROOT / "frontend" / "dist" / "index.html").is_file():
        parser.error("Build the frontend first.")
    ledger = (ROOT / "../../product-development/api-usage.sqlite3").resolve()
    sys.path.insert(0, str(ROOT))
    for key in list(os.environ):
        if key.startswith("LLM_"):
            del os.environ[key]
    # Explicit values also take precedence over an optional project .env.
    os.environ.update(AI_MODE="llm", RDP_PUBLIC_ORIGIN="", AI_GENERATION_ENABLED="false",
                      AI_ENRICHMENT_ENABLED="false", LLM_REQUEST_LIMIT="", LLM_BUDGET_USD="",
                      LLM_API_KEY="", RDP_GUIDE_ASSET_DIR=str(args.assets.resolve()) if args.assets else "")
    for task in ("schema", "dialogue", "extract", "summary", "knowledge_route"):
        os.environ["LLM_" + task.upper() + "_API_KEY"] = ""
    if args.trial:
        if not os.environ.get("OPENAI_API_KEY"):
            parser.error("The existing official OpenAI key is not configured.")
        if not ledger.is_file():
            parser.error("The existing usage ledger is missing.")
        rows = read_ledger(ledger)
        if not TRIAL_FIRST_N <= len(rows) < TRIAL_LAST_N or sum(row[1] for row in rows) >= TRIAL_TOTAL_BUDGET:
            parser.error("The visitor trial has no remaining approved allowance.")
    else:
        os.environ["OPENAI_API_KEY"] = ""

    from backend.app.main import create_app
    from backend.app.providers import DEFAULT_OUTPUT_LIMITS, LLMProvider
    from backend.app.usage import RequestAllowance, UsageLimitError

    class TrialAllowance(RequestAllowance):
        lock = Lock()

        def reserve(self, context):
            task = context["task"]
            if task not in TASK_LIMITS:
                raise UsageLimitError("この試用では会話と意見抽出だけが利用できます。")
            with self.lock:
                rows = read_ledger(self.path)
                used = sum(1 for kind, _ in rows[TRIAL_FIRST_N:] if kind == task)
                if len(rows) < TRIAL_FIRST_N or used >= TASK_LIMITS[task]:
                    raise UsageLimitError("この試用の利用枠に達しました。")
                super().reserve(context)

    limits = {**DEFAULT_OUTPUT_LIMITS, "dialogue": 1200, "extract": 4096}
    provider = LLMProvider(config={
        "model": MODEL, "base_url": ENDPOINT, "reasoning_effort": "low",
        "timeout_seconds": 60, "max_input_bytes": 32768,
        "max_completion_tokens": limits,
        "roles": {task: {
            "provider": "openai", "model": MODEL, "base_url": ENDPOINT,
            "reasoning_effort": "low", "response_format": "json_schema",
            "timeout_seconds": 60, "max_input_bytes": 32768, "max_output_tokens": limit,
        } for task, limit in limits.items()},
    })
    if args.trial:
        provider.allowance = TrialAllowance(ledger, TRIAL_LAST_N, TRIAL_TOTAL_BUDGET)
    app = create_app(database_url=dsn, ai_mode="llm", provider=provider, generation_enabled=args.trial)
    port = 8040 if args.trial else 8041 if args.editor_check else 8039
    print(f"http://127.0.0.1:{port}/visit  http://127.0.0.1:{port}/admin/results", flush=True)
    uvicorn.run(app, host="127.0.0.1", port=port, proxy_headers=False, access_log=False)


if __name__ == "__main__":
    main()
