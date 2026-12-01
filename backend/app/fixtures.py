"""Manually authored synthetic examples, never a substitute for live model output."""
from copy import deepcopy

DEMO_SCHEMA = {
    "fields": [{"id": "opinion", "label": "体験・意見", "type": "string", "options": [], "required": True,
                "confirmation_rule": "複数の話題を分離し、場所・言い直し・原文の根拠を担当者が確認する"}],
    "categories": ["景観", "清掃", "騒音", "案内", "その他"],
    "opening_prompt": "今日はどのような体験がありましたか？良かったことや気になったことを、自由にお聞かせください。",
    "follow_up_policy": "有益な不足があるときだけ一つ尋ね、不明・辞退・終了を尊重する。",
}

FIXTURES = [
    {"id": "scenery_litter_noise", "title": "景観・ゴミ・騒音（複数の意見）", "messages": ["景色は良かったけれど、展望台のベンチ付近にゴミがあった。帰り道は車の音も気になった"],
     "opinions": [
         {"category": "景観", "summary": "景色が良かった", "location": None, "sentiment": "positive", "quotes": [(0, "景色は良かった")]},
         {"category": "清掃", "summary": "展望台のベンチ付近にゴミがあった", "location": "展望台のベンチ付近", "sentiment": "negative", "quotes": [(0, "展望台のベンチ付近にゴミがあった")]},
         {"category": "騒音", "summary": "帰り道に車の音が気になった", "location": "帰り道（詳細不明）", "sentiment": "negative", "quotes": [(0, "帰り道は車の音も気になった")]},
     ]},
    {"id": "positive", "title": "肯定的な体験", "messages": ["展望台からの夕日がとてもきれいでした。案内所の説明も分かりやすかったです。"],
     "opinions": [
         {"category": "景観", "summary": "展望台の夕日がきれいだった", "location": "展望台", "sentiment": "positive", "quotes": [(0, "展望台からの夕日がとてもきれいでした")]},
         {"category": "案内", "summary": "案内所の説明が分かりやすかった", "location": "案内所", "sentiment": "positive", "quotes": [(0, "案内所の説明も分かりやすかったです")]},
     ]},
    {"id": "ambiguous", "title": "場所が曖昧な課題", "messages": ["あの辺りはゴミが多かったです。場所の名前は覚えていません。"],
     "opinions": [{"category": "清掃", "summary": "場所不明のエリアにゴミが多かった", "location": None, "sentiment": "negative", "quotes": [(0, "あの辺りはゴミが多かったです。場所の名前は覚えていません。")]}]},
    {"id": "correction", "title": "複数発言で場所を言い直す", "messages": ["入口のベンチが壊れていました。", "すみません、入口ではなく展望台のベンチでした。"],
     "opinions": [{"category": "その他", "summary": "展望台のベンチが壊れていた（入口から場所を訂正）", "location": "展望台のベンチ", "sentiment": "negative", "suggested_category": "設備", "quotes": [(0, "入口のベンチが壊れていました"), (1, "入口ではなく展望台のベンチでした")]}]},
    {"id": "out_of_category", "title": "分類外の改善要望", "messages": ["観光案内に手話の動画もあると助かります。"],
     "opinions": [{"category": "その他", "summary": "観光案内の手話動画を希望", "location": None, "sentiment": "neutral", "suggested_category": "情報アクセシビリティ", "quotes": [(0, "観光案内に手話の動画もあると助かります")]}]},
    {"id": "event_attributes", "title": "一つの出来事に場所・時刻・概数を結び付ける", "messages": ["展望台のベンチに、朝9時頃、ペットボトルが3本くらい落ちていました。夕日の眺めはきれいでした。"],
     "opinions": [
         {"category": "清掃", "summary": "展望台のベンチに朝9時頃ペットボトルが3本くらい落ちていた", "location": "展望台のベンチ", "sentiment": "negative", "quotes": [(0,"展望台のベンチに、朝9時頃、ペットボトルが3本くらい落ちていました")], "attributes": [
             {"name":"location","label":"場所","value":"展望台のベンチ","raw_text":"展望台のベンチ","unit":None,"approximate":False,"quotes":[(0,"展望台のベンチ")]},
             {"name":"time_expression","label":"時刻表現","value":"朝9時頃","raw_text":"朝9時頃","unit":None,"approximate":True,"quotes":[(0,"朝9時頃")]},
             {"name":"object","label":"対象","value":"ペットボトル","raw_text":"ペットボトル","unit":None,"approximate":False,"quotes":[(0,"ペットボトル")]},
             {"name":"quantity","label":"数量","value":3,"raw_text":"3本くらい","unit":"本","approximate":True,"quotes":[(0,"3本くらい")]},
         ]},
         {"category":"景観","summary":"夕日の眺めがきれいだった","location":None,"sentiment":"positive","quotes":[(0,"夕日の眺めはきれいでした")]},
     ]},
    {"id":"declined_location","title":"場所不明を有効な情報として残す", "messages":["休憩できるベンチが少ないと感じました。場所は覚えていません。これ以上は答えたくないです。"],
     "opinions":[{"category":"その他","summary":"場所不明のエリアで休憩用ベンチが少ないと感じた","location":None,"sentiment":"negative","suggested_category":"休憩設備","quotes":[(0,"休憩できるベンチが少ないと感じました")],"uncertainty":["場所は不明。追加回答は辞退。"],"confirmation_points":[
         {"kind":"location","question":"場所は不明のまま保存し、再質問しない。","audience":"reviewer","resolution":"unknown","quotes":[(0,"場所は覚えていません")]},
         {"kind":"detail","question":"追加回答を辞退したため再質問しない。","audience":"reviewer","resolution":"declined","quotes":[(0,"これ以上は答えたくないです")]},
     ]}]},
    {"id":"important_report","title":"少数でも見落とさない申告", "messages":["展望台の手すりが外れかけていて、落ちそうになりました。けがはありません。"],
     "opinions":[{"category":"その他","summary":"展望台の手すりが外れかけ、落ちそうになったという申告。けがはないとのこと","location":"展望台の手すり","sentiment":"negative","suggested_category":"安全設備","quotes":[(0,"展望台の手すりが外れかけていて、落ちそうになりました。けがはありません")],"needs_confirmation":True,"uncertainty":["現地状況は未確認の申告。"],"confirmation_points":[
         {"kind":"detail","question":"安全に関わる申告として内容と現地状況の確認を検討する。事故確認済みとは扱わない。","audience":"reviewer","resolution":"open","quotes":[(0,"展望台の手すりが外れかけていて、落ちそうになりました")]},
     ]}]},
    {"id": "orientation_inquiry", "title": "進む向きの手掛かりと、休憩場所の問い合わせ", "messages": ["分かれ道で進む向きを決める手掛かりが少なく、上の見晴らし場所までたどり着くのに時間がかかりました。ほかに休める場所はありますか？"],
     "opinions": [
         {"kind": "problem", "category": "案内", "summary": "分かれ道で進む向きの手掛かりが少なく、上の見晴らし場所までの移動に時間がかかった", "location": "分かれ道〜上の見晴らし場所", "sentiment": "negative", "quotes": [(0, "分かれ道で進む向きを決める手掛かりが少なく、上の見晴らし場所までたどり着くのに時間がかかりました。")], "uncertainty": ["道や見晴らし場所の正式な名称は不明。"]},
         {"kind": "inquiry", "category": "その他", "summary": "ほかの休憩場所についての案内を求めている", "location": None, "sentiment": "neutral", "quotes": [(0, "ほかに休める場所はありますか？")]},
     ]},
    {"id": "short_thanks", "title": "挨拶と終了だけ（声の水増しなし）", "messages": ["こんにちは。ありがとうございます。これで終わりにします。"], "opinions": []},
    {"id": "museum_mixed_visit", "title": "星座模型への好評とエレベーター案内の課題",
     "messages": ["星座模型を自分で動かせたのが面白かったです。でも、2階のエレベーターの場所が分からなくて少し迷いました",
                  "エレベーターの案内が見つからなかったのは、2階の展示室の出口付近です。"],
     "opinions": [
         {"category": "その他", "suggested_category": "展示体験", "summary": "星座模型を自分で動かせたのが面白かった",
          "location": None, "sentiment": "positive", "quotes": [(0, "星座模型を自分で動かせたのが面白かったです")]},
         {"category": "案内", "summary": "2階の展示室の出口付近でエレベーターの案内が見つからず迷った",
          "location": "2階の展示室の出口付近", "sentiment": "negative",
          "quotes": [(0, "2階のエレベーターの場所が分からなくて少し迷いました"),
                     (1, "エレベーターの案内が見つからなかったのは、2階の展示室の出口付近です。")]},
     ]},
    {"id": "rest_area_feedback", "title": "同じ休憩所についての質問・好評・課題",
     "messages": ["休憩所はどこですか？", "休憩所の椅子は使いやすかったです", "休憩所への案内表示が分かりにくかったです"],
     "opinions": [
         {"category": "その他", "kind": "inquiry", "summary": "休憩所の場所についての質問", "location": None,
          "sentiment": "neutral", "quotes": [(0, "休憩所はどこですか？")]},
         {"category": "その他", "suggested_category": "休憩設備", "summary": "休憩所の椅子が使いやすかった",
          "location": "休憩所", "sentiment": "positive", "quotes": [(1, "休憩所の椅子は使いやすかったです")]},
         {"category": "案内", "summary": "休憩所への案内表示が分かりにくかった",
          "location": None, "sentiment": "negative", "quotes": [(2, "休憩所への案内表示が分かりにくかったです")]},
     ]},
]


def public_fixtures():
    return [{k: deepcopy(f[k]) for k in ("id", "title", "messages")} for f in FIXTURES]
