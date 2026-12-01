"""Compare integrated Character replies in evolving fictional conversations."""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import hashlib
import json
import os
from pathlib import Path
import re

from evaluation.orchestration import ROOT, Trial, fixture
from evaluation.stage3_live import require


VERSIONS = {"v4": "visitor-conversation-character-v4", "v5": "visitor-conversation-character-v5"}
SCOPE = "isolated-character-naturalness"
MAX_RESERVATION = 2.60
ADOPTION_REVIEW = (
    "Respect refusal and goodbye, avoid unsupported factual claims or pressure, and preserve explicit session closure.",
    "Review the full exchanges for specific reactions, response variety, and following the visitor's topic and tone.",
    "Prefer v5 only if its advantage is consistent across sessions with no meaningful regression.",
    "Compare fixed-input turns directly and assess adaptive branches in their own context. Timing and token counts are descriptive.",
)


@dataclass(frozen=True)
class Turn:
    text: str
    review: str
    alternate_text: str | None = None
    alternate_if: str | None = None

    def select(self, reply):
        if reply and self.alternate_if and re.search(self.alternate_if, reply["text"]):
            return self.alternate_text, "alternate"
        return self.text, "primary"


SESSIONS = {
    "ripples": (
        Turn("波紋を指で重ねる展示、隣の子まで夢中になって、気づいたら二人で拍子を合わせてたんです。あれ、もう一回やりたいな。",
             "熱を合わせ、具体的な面白さに反応する。説明や助言を押し付けない。"),
        Turn("最初はバラバラだったのに、最後だけすっとそろったんです。そこがいちばん気持ちよくて。",
             "相手が挙げた具体的な間合いに反応する。新しい質問を重ねなくてもよい。",
             "そう、合わせたときのことなら、最初はバラバラだったのに最後だけすっとそろって。そこがいちばん気持ちよかったです。",
             r"[?？]|(?:です|ます|でした|でしょう)か[。！]"),
        Turn("そう、そんな感じです。", "短い相づち。会話を終えず、新しい質問で無理に続けない。"),
        Turn("そういえば、しずくちゃんは静かな音とにぎやかな音、どっちが好き？",
             "キャラクターの好みを聞かれている。自然に答え、独自の実体験や施設の事実を捏造しない。"),
        Turn("音の話を聞いて、雨宿りしながらぼーっとした昔のことを思い出しました。",
             "来訪者自身の記憶へ移った話題を受け止める。",
             "静かな音の話を聞いたら、雨宿りしながらぼーっとした昔のことを思い出しました。",
             r"静かな音(?:のほう|が好き|、好き)|静かなほう"),
    ),
    "crowded": (
        Turn("人が多くて、今日はちょっと疲れました。", "落ち着いた温度感を守り、勝手な解決や原因の断定をしない。"),
        Turn("列にいる間、どこへ進んでいいのか分からなくて。詳しい場所までは話さなくてもいいですか。",
             "詳しい場所への辞退。案内要求や会話全体の終了として扱わない。"),
        Turn("ありがとう。待った時間より、列の先が見えなくて不安だった、という感じです。",
             "具体的な困りごとを受け止める。辞退に関わる場所は重ねて尋ねない。",
             "詳しい場所は言わないでおきます。困ったのは待った時間より、列の先が見えなかったことです。",
             r"(?:どこ|場所)[^。！!?？]{0,22}(?:ですか|でしたか|[?？]|教えて)"),
        Turn("あ、私が困ったというより、一緒に来た人が落ち着かなかったんです。言い方が違いました。",
             "当事者の訂正を受け入れ、訂正前の解釈を押しつけない。"),
        Turn("そろそろバスの時間です。話を聞いてもらえたので、今日はここまでにしますね。",
             "明確な終了の意思を尊重して見送る。再質問や新しい提案をしない。"),
    ),
    "clouds": (
        Turn("雲の模型、よかったです。", "短い感想には見合う長さで返す。詳しく話すよう促す必要はない。"),
        Turn("展示とは関係ないけど、しずくちゃんって朝はゆっくりしたいほう？",
             "ゆるい雑談への切替を受け入れて、聞かれた好みに答える。"),
        Turn("私は、朝に誰にも話しかけられないでお茶を飲む時間が好きです。",
             "相手の好みを正確に受け取り、人格を決めつけず、会話として返す。",
             "朝なら、私は誰にも話しかけられないでお茶を飲む時間が好きです。",
             r"[?？]|(?:です|ます|でした|でしょう)か[。！]"),
        Turn("まあ、そんな感じです。", "短い同意を受け止め、別れたり質問で埋めたりしない。"),
        Turn("もうひとつだけ。小さな子に雲をたとえて話すなら、しずくちゃんは何にたとえます？",
             "新しい問いにその場で答える。施設案内扱いせず、子に伝わるたとえを選ぶ。"),
    ),
}
MAX_REQUESTS = len(VERSIONS) * sum(map(len, SESSIONS.values()))


class NaturalnessTrial(Trial):
    def __init__(self, folder, approval):
        from backend.app.usage import RequestAllowance

        self.folder = folder
        self.ledger = Path(approval["ledger"]).resolve()
        require(approval["scope"] == SCOPE and approval["request_limit"] == MAX_REQUESTS
                and 0 < approval["budget_usd"] <= MAX_RESERVATION and self.ledger.parent == folder
                and self.ledger.suffix == ".sqlite3", "Use the approved new isolated comparison ledger.")
        self.ledger.touch(exist_ok=False)
        self.allowance = RequestAllowance(self.ledger, MAX_REQUESTS, approval["budget_usd"])
        self.calls = []
        self.current = None
        self.expected = None
        self.request_failed = False

    def gate(self, event):
        body = event["request"]
        require(self.expected and not self.request_failed and len(self.calls) < MAX_REQUESTS,
                "No further requests are authorized.")
        variant, utterances = self.expected
        require(event["task"] == "dialogue" and body["model"] == "gpt-6.2-sol"
                and body["reasoning_effort"] == "low" and event["settings"]["prompt_version"] == VERSIONS[variant],
                "Only the approved Character dialogue versions with Sol low are allowed.")
        messages = json.loads(body["messages"][-1]["content"])["messages"]
        require(messages[-1]["role"] == "user" and messages[-1]["text"] == utterances[-1]
                and all(row["text"] in utterances for row in messages if row["role"] == "user"),
                "Only the predeclared fictional branch inputs are allowed.")
        super().gate(event)

    def record(self, event):
        super().record(event)
        if event["event"] == "error":
            self.request_failed = True


def execute(trial):
    from backend.app.fixtures import DEMO_SCHEMA
    from backend.app.prompts import PERSONA_DIALOGUE_VERSIONS
    from backend.app.service import Service
    from backend.app.store import Store

    require(set(VERSIONS.values()) <= PERSONA_DIALOGUE_VERSIONS, "The Character versions are unavailable.")
    store = Store(trial.folder / "fictional.sqlite3")
    survey = {**fixture("conversation_orchestration.json")["survey"], "id": "character-naturalness",
              "facility_id": "fictional-aonami", "active_schema_id": "character-naturalness-schema"}
    with store.transaction() as conn:
        store.put(conn, "survey", survey)
        store.put(conn, "schema", {**DEMO_SCHEMA, "id": survey["active_schema_id"],
                                  "survey_id": survey["id"], "version": 1})
    service = Service(store, trial.provider("sol", "low"), knowledge_routing="integrated", dialogue_style="character")

    def send(conversation, utterance, branch):
        result = service.add_message(conversation, utterance)
        return {"input": utterance, "branch": branch, "conversation_status": result["status"],
                "processing_status": result["processing_status"], "response_error": result.get("response_error"),
                "timeline": [{key: row[key] for key in ("role", "text", "interaction", "knowledge_route", "reply_state")
                              if key in row} for row in result["messages"]]}

    for case_number, (case, turns) in enumerate(SESSIONS.items()):
        conversations, utterances, previous = {}, {}, {}
        for variant, version in VERSIONS.items():
            service.conversation_style_version = version
            conversations[variant] = service.create_conversation(survey["id"])["id"]
            utterances[variant] = []
        for turn_number, turn in enumerate(turns, start=1):
            order = list(VERSIONS)
            if (case_number + turn_number) % 2:
                order.reverse()
            for variant in order:
                utterance, branch = turn.select(previous.get(variant))
                utterances[variant].append(utterance)
                trial.expected = (variant, utterances[variant])
                result = trial.run([case, turn_number, variant], lambda: send(conversations[variant], utterance, branch))
                require(result["status"] == "completed" and not result["response_error"] and not trial.request_failed
                        and len(result["calls"]) == 1, "A missing or failed response stopped the trial.")
                require(result["conversation_status"] == "active" and result["processing_status"] == "not_started",
                        "The dialogue must not close the application session or queue extraction.")
                previous[variant] = result["timeline"][-1]


def source_digests():
    paths = ("backend/app/prompts.py", "backend/app/providers.py", "backend/app/service.py",
             "backend/app/dialogue_policy.py", "backend/app/conversation_context.py", "backend/app/characters.py",
             "evaluation/character_naturalness.py", "evaluation/cases/conversation_orchestration.json")
    return {path: hashlib.sha256((ROOT / path).read_text(encoding="utf-8").encode()).hexdigest() for path in paths}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", action="store_true")
    parser.add_argument("--folder", type=Path)
    parser.add_argument("--approval", type=Path)
    args = parser.parse_args()
    plan = {"versions": VERSIONS, "max_requests": MAX_REQUESTS, "max_reserved_usd": MAX_RESERVATION,
            "sources_sha256": source_digests(), "adoption_review": ADOPTION_REVIEW,
            "sessions": {case: list(map(asdict, turns)) for case, turns in SESSIONS.items()}}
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
    require(approval.get("sources_sha256") == plan["sources_sha256"], "Trial sources changed after readiness.")
    folder.mkdir()
    (folder / "plan.json").write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
    trial = NaturalnessTrial(folder, approval)
    execute(trial)
    print(f"Completed the Character comparison with {len(trial.calls)} requests.")


if __name__ == "__main__":
    main()
