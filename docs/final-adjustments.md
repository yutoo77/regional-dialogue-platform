# 最終調整の確認手順

## 施設の対話モデルを選ぶ

管理者でログインし、「案内役」の「詳細設定 → 対話AI」を開きます。Lunaは「なし・低・中・高」、Solは「低・中・高」から選べます。「起動設定に従う」に戻すと、`LLM_DIALOGUE_*` または共通 `LLM_*` の設定を使います。公式OpenAIと利用上限を設定したLive構成で、検索の起動設定がHybridまたはAgenticなら、同じ欄で検索方式も選べます。保存後に新しい会話を始めると変更が反映されます。

保存した選択は同じ施設の次の会話から有効です。すでに始まった会話には開始時点のモデルと推論強度が残ります。統合ルーティングではそのモデルで通常の応答と意図判定を行います。施設案内、意見抽出、話題の判定、要約は工程別のサーバー設定を使います。施設の選択を切り替えても、共有の回数・費用上限と台帳が使われます。

![現在の対話AI設定](screenshots/final-pdf-materials/admin-ai-agentic-preview.png)

現在の画面でSol・低・Agenticを未保存の状態で選んだ例です。LunaとSolの保存・再読み込みは別の隔離PostgreSQLで確認し、実際に送るモデル・推論強度は契約試験で照合しました。

## 実AIの設定と評価

Composeの実AI構成は `integrated`・`hybrid`・`natural` が初期値です。対話方式の比較候補は `RDP_DIALOGUE_STYLE=current|simple|context`、意味的な話題判定の比較候補は `RDP_SEMANTIC_TOPIC_JUDGE=embedding|llm` です。後者は `RDP_SEMANTIC_TOPICS=true` とローカルEmbeddingを設定したWorkerで有効になります。案内生成には `LLM_GUIDANCE_*` または起動時の対話設定が使われます。 [工程別設定と比較手順](evaluation/orchestration-live-2026-11-30/README.md)

実モデル比較後の推奨は、対話と統合ルーティングにSol（low）・Character、案内にSol（medium）、Agenticの根拠判定にLuna（low）、抽出と要約にSol（low）です。Embeddingで絞った話題の判定にはSol（medium）を使います。 [今回の対話・案内評価](evaluation/final-quality-2026-11-30/README.md) · [前回のモデル比較と実画面](evaluation/orchestration-live-2026-11-30/README.md)

## 音声で試す

職員画面の「端末」で音声入力の方式と言語を選び、「来訪者画面を開く」を押します。会話を開始し、マイクを一度押して録音します。停止後に表示された文字起こしを編集し、「送る」を押すと発言になります。ローカルモデル・Beam Search・VADの切り替えはアプリの再起動で反映します。 [Windows・Composeの設定手順](stt-configuration.md)

引き渡し先では、取得したモデルのパスと認識方式を[音声入力の設定](stt-configuration.md)で指定します。実AIは[利用先のキー・台帳・予算の初期設定](real-ai-setup.md)から始めます。

Edgeの仮想マイクで録音を一度の操作で始め、実faster-whisper Smallの結果が編集欄へ出ることを確認しました。合成音声から認識した「展示がとても良かったです 案内も分かりやすかったです」は、停止操作から欄への表示まで8.10秒でした。この試行は録画とVRMのソフトウェア描画を伴い、[WAV単体の計測](evaluation/stt-cpu-final.md)とは実行条件が異なります。

続いて同じ会話の入力欄に架空の会話例を入れ、明示送信しました。模擬AIの返答を実VOICEVOXで再生し、人物VRMの口形が再生中に動くこと、会話終了後に職員が意見と発言を開き、訂正欄と対応登録に進めることを確認しました。 [最終版の下書きと職員の画面](screenshots/README.md) · [VRM素材の利用条件](third-party-notices.md)

正式な配備には [初回起動と移行](docker-compose.md) を使ってください。模擬・実AIのモードや利用上限は従来の配備設定で管理します。
