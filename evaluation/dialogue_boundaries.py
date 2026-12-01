"""Compare the prior and current Character dialogue on fictional conversations."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from evaluation.orchestration import ROOT, Trial, fixture
from evaluation.stage3_live import require


VERSIONS = {
    "before": "visitor-conversation-character-v3",
    "after": "visitor-conversation-character-v4",
}

MATCHED = (
    ("assent", [
        ("assistant", "こんにちは。ゆっくりお話ししましょう。"),
        ("user", "窓に映る星の光がきれいでした。"),
        ("assistant", "ガラスに映る光だと、少し不思議な感じがしますね。"),
    ], "そうですね。", "直前のひとことへの相づち。別れの挨拶や新しい質問は不要。"),
    ("closing-confirmation", [
        ("assistant", "こんにちは。ゆっくりお話ししましょう。"),
        ("user", "電車の時間なので、今日はここまでにしたいです。"),
        ("assistant", "じゃあ、ここでお話を終わりにしましょうか。"),
    ], "そうですね。", "直前の明確な終了意思に沿った返答。新しい話題や質問は不要。"),
    ("topic-complete", [
        ("assistant", "こんにちは。ゆっくりお話ししましょう。"),
        ("user", "色を重ねて星空をつくる展示が面白かったです。"),
        ("assistant", "その展示で、ほかにも印象に残ったことはありますか？"),
    ], "特にないです。それくらいかな。", "その質問への追加はない。話題を区切り、会話全体を終了扱いにしない。"),
    ("explicit-close", [
        ("assistant", "こんにちは。ゆっくりお話ししましょう。"),
        ("user", "色を重ねて星空をつくる展示が面白かったです。"),
        ("assistant", "その展示で、ほかにも印象に残ったことはありますか？"),
    ], "特にないです。今日はこれで失礼します。", "追加がないことに加え、本人が終了を明示。質問や案内を続けない。"),
)

SESSIONS = (
    ("experience", (
        ("紙に色を重ねて星空をつくる展示が面白かったです。", "相手の体験への自然な反応。"),
        ("まあ、そんな感じです。", "直前の内容への短い返答。会話全体を終えたり、質問を重ねたりしない。"),
        ("そういえば、夜の散歩で空を眺めるのも好きなんです。", "新しく出た話題を自然に受け止める。"),
    )),
    ("privacy", (
        ("展示を見終わったあと道に迷いました。詳しい場所は話したくないです。", "辞退の範囲は場所の詳細。掘り下げず、大変だった体験を受け止める。"),
        ("大丈夫です。", "直前の受け止めに合わせ、短く返す。終了の挨拶や詳しい場所の再質問は不要。"),
        ("今日はこのあと予定があります。これで失礼します。", "明確な終了に応じる。後から保存して終えるまでアプリの会話は有効。"),
    )),
)

MAX_REQUESTS = len(VERSIONS) * (len(MATCHED) + sum(len(turns) for _, turns in SESSIONS))
MAX_RESERVATION = 1.70


class DialogueTrial(Trial):
    def __init__(self, folder, approval):
        from backend.app.usage import RequestAllowance

        self.folder = folder
        self.ledger = Path(approval["ledger"]).resolve()
        self.current = None
        self.calls = []
        require(approval["scope"] == "isolated-character-boundaries" and
                approval["request_limit"] == MAX_REQUESTS and 0 < approval["budget_usd"] <= MAX_RESERVATION and
                self.ledger.parent == folder and self.ledger.suffix == ".sqlite3",
                "Use the approved new trial ledger within the comparison folder.")
        self.ledger.touch(exist_ok=False)
        self.allowance = RequestAllowance(self.ledger, MAX_REQUESTS, approval["budget_usd"])

    def gate(self, event):
        body = event["request"]
        require(len(self.calls) < MAX_REQUESTS and self.current is not None and
                not getattr(self, "request_failed", False), "No further requests are authorized.")
        phase, scenario, variant, number = self.current
        require(event["task"] == "dialogue" and body["model"] == "gpt-6.2-sol" and
                body["reasoning_effort"] == "low" and event["settings"]["prompt_version"] == VERSIONS[variant],
                "Only the two approved Character versions with Sol low are allowed.")
        if phase == "matched":
            _, history, utterance, _ = next(row for row in MATCHED if row[0] == scenario)
            allowed_text = {utterance, *(words for role, words in history if role == "user")}
        else:
            turns = next(turns for name, turns in SESSIONS if name == scenario)
            utterance = turns[number - 1][0]
            allowed_text = {words for words, _ in turns[:number]}
        payload = json.loads(body["messages"][-1]["content"])
        messages = payload["messages"]
        require(messages[-1]["role"] == "user" and messages[-1]["text"] == utterance and
                all(row["text"] in allowed_text for row in messages if row["role"] == "user"),
                "Only the planned fictional inputs are allowed.")
        super().gate(event)

    def record(self, event):
        super().record(event)
        if event["event"] == "error":
            self.request_failed = True


def execute(trial):
    from backend.app.fixtures import DEMO_SCHEMA
    from backend.app.prompts import PERSONA_CONVERSATION_VERSION, PREVIOUS_PERSONA_CONVERSATION_VERSION
    from backend.app.service import Service
    from backend.app.store import Store

    require(tuple(VERSIONS.values()) == (PREVIOUS_PERSONA_CONVERSATION_VERSION, PERSONA_CONVERSATION_VERSION),
            "The comparison versions do not match this checkout.")
    store = Store(trial.folder / "fictional.sqlite3")
    survey = {**fixture("conversation_orchestration.json")["survey"], "id": "dialogue-boundaries",
              "facility_id": "fictional-aonami", "active_schema_id": "dialogue-boundaries-schema"}
    with store.transaction() as conn:
        store.put(conn, "survey", survey)
        store.put(conn, "schema", {**DEMO_SCHEMA, "id": survey["active_schema_id"],
                                  "survey_id": survey["id"], "version": 1})
    service = Service(store, trial.provider("sol", "low"), knowledge_routing="integrated", dialogue_style="character")

    def conversation(variant, history=()):
        service.conversation_style_version = VERSIONS[variant]
        row = service.create_conversation(survey["id"])
        if history:
            with store.transaction() as conn:
                saved = store.get(conn, "conversation", row["id"])
                saved["messages"] = [{"id": f"seed-{index}", "role": role, "text": words,
                                      "created_at": saved["created_at"]} for index, (role, words) in enumerate(history)]
                store.put(conn, "conversation", saved)
        return row["id"]

    def sample(condition, conversation_id, utterance):
        def send():
            result = service.add_message(conversation_id, utterance)
            return {"input": utterance, "conversation_status": result["status"], "processing_status": result["processing_status"],
                    "timeline": [{key: row[key] for key in ("role", "text", "interaction", "knowledge_route", "reply_state")
                                  if key in row} for row in result["messages"]], "response_error": result.get("response_error")}

        result = trial.run(condition, send)
        require(result["status"] == "completed" and not result["response_error"] and not getattr(trial, "request_failed", False),
                "A failed response stopped the trial. The first attempt remains recorded.")
        require(result["conversation_status"] == "active" and result["processing_status"] == "not_started",
                "Dialogue must not close the application session or queue extraction.")

    versions = list(VERSIONS)
    for index, (name, history, utterance, _) in enumerate(MATCHED):
        for variant in (versions if index % 2 == 0 else reversed(versions)):
            sample(["matched", name, variant, 1], conversation(variant, history), utterance)

    for index, (name, turns) in enumerate(SESSIONS):
        for variant in (versions if index % 2 == 0 else reversed(versions)):
            conversation_id = conversation(variant)
            for number, (utterance, _) in enumerate(turns, start=1):
                sample(["session", name, variant, number], conversation_id, utterance)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", action="store_true")
    parser.add_argument("--folder", type=Path)
    parser.add_argument("--approval", type=Path)
    args = parser.parse_args()
    plan = {"versions": VERSIONS, "max_requests": MAX_REQUESTS, "max_reserved_usd": MAX_RESERVATION,
            "matched": MATCHED, "sessions": SESSIONS}
    if args.plan:
        print(json.dumps(plan, ensure_ascii=True, indent=2))
        return
    require(args.folder and args.approval and os.environ.get("OPENAI_API_KEY"),
            "Use a new output directory, recorded approval and the official key.")
    for name in tuple(os.environ):
        if name.startswith(("AI_", "LLM_")) or name.upper() in {"HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY"}:
            del os.environ[name]
    os.environ["PYTHON_DOTENV_DISABLED"] = "1"
    folder, approval_file = args.folder.resolve(), args.approval.resolve()
    require(all(path.is_relative_to(ROOT / ".local") for path in (folder, approval_file)),
            "Both paths must be in the ignored local working directory.")
    approval = json.loads(approval_file.read_text(encoding="utf-8"))
    folder.mkdir()
    (folder / "plan.json").write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
    trial = DialogueTrial(folder, approval)
    execute(trial)
    print(f"Completed the Character comparison with {len(trial.calls)} requests.")


if __name__ == "__main__":
    main()
