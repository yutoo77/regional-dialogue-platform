# Regional Dialogue Platform（RDP）

RDPは、科学館や公園の来訪者が案内役と話しながら感想や困りごとを伝え、職員がその声を施設改善に活かすためのWebアプリです。地域科学研究所でのインターンシップで開発し、成果物として提出しました。

「展示は面白かったけれど、帰りに出口が分かりづらかった」。そんな短い一言も、施設を見直す手がかりになります。アンケートを書く時間を取りづらい来訪者が、その場で話せる入口を作りたかったのが着想です。職員は、届いた声を話題や傾向から探し、気になるときに発言までさかのぼれます。

[![鳥型の案内役が休憩所を案内する来訪者画面](docs/screenshots/final-handoff/visitor.png)](docs/screenshots/final-handoff/visitor.png)

架空の星舟科学館で、来訪者が休憩所を尋ねた模擬AIデモ。案内の出典は同じ画面から確認できます。

[使い方](#試してみる) · [構成図](#システム構成) · [技術資料と評価](#技術資料と評価)

## 来訪者の声が施設に届くまで

1. **来訪者は、案内役に質問したり、体験を話したりする。** 文字とマイクを使えます。音声は編集できる下書きになり、本人が送信した発言を会話に保存します。施設案内は、登録資料に照らして答え、出典を添えます。
2. **職員は、改善に役立つ声を探す。** 会話が終わると、意見が引用とともに届きます。評価や話題から探し、必要な意見だけ原文を開いて確認・訂正できます。訂正前の案と原文は残り、対応の検討も記録できます。
3. **管理者は、調査や案内資料を整える。** 調査の目的、案内役、職員の権限を施設ごとに設定します。「運用状況」では期限切れの資料や整理が滞っている箇所を見つけ、そのまま対応へ進めます。

| 職員が意見と原文を照合 | 管理者が期限切れの資料を確認 |
| --- | --- |
| [![意見と、言い直す前後の発言](docs/screenshots/final-pdf-materials/real-staff-corrected-source.png)](docs/screenshots/final-pdf-materials/real-staff-corrected-source.png) | [![運用状況と期限切れの案内資料](docs/screenshots/final-audit/admin-operations-desktop.png)](docs/screenshots/final-audit/admin-operations-desktop.png) |
| 架空施設での実AI試行。来訪者が「入口」を「出口」と言い直した経緯を確認できます。 | 架空施設の模擬AIデモ。期限切れの資料から編集画面へ進めます。 |

[画面ギャラリー](docs/screenshots/README.md) · [会話・出典・抽出結果をたどる](docs/evaluation/final-case-study/README.md)

## システム構成

~~~mermaid
flowchart LR
  Visitor["来訪者<br/>入力・出典・読み上げ"] --> Web["Caddy<br/>同一オリジン"]
  Staff["職員・管理者<br/>意見・資料・運用"] --> Web
  Web --> API["FastAPI<br/>対話・検索・権限"]
  API -->|"原文・返答・資料・ジョブ"| DB[("PostgreSQL")]
  DB -->|"会話終了後のジョブ"| Worker["独立Worker<br/>抽出・引用照合・関連話題"]
  Worker -->|"原文に紐付く意見・処理状況"| DB
  API -->|"対話・根拠判断・案内"| LLM["工程別LLM<br/>実AI構成"]
  Worker -->|"抽出・任意の要約と意味判定"| LLM
  API -->|"資料検索"| Embedding["Ollama / EmbeddingGemma<br/>任意"]
  Worker -->|"近い意見の検索"| Embedding
  API -->|"音声を文字に・返答を読み上げ"| Audio["Whisper / VOICEVOX<br/>任意"]
~~~

ブラウザの画面はReactとTypeScript、3Dの案内役はThree.jsで実装しています。PostgreSQLが、会話の原文、資料と収集設定の版、職員の訂正、ジョブを保持します。図はDocker Composeの基本構成と、用途に応じて追加する実AI・音声サービスを示しています。[処理経路とデータモデル](docs/architecture.md)

- **施設案内は、その時点で使える資料から答える。** 語句に強いBM25と意味の近さを扱うEmbeddingGemmaをHybrid RAGで組み合わせます。Agenticを選ぶと、最初の検索で根拠が足りない場合に探し直せます。資料の版と有効期間、引用をアプリ側で照合し、確認できる記述を示すか、回答を保留します。
- **会話と、職員向けの整理を分ける。** まず来訪者の発言を保存し、会話が終わると独立Workerに処理を渡します。AIは意図や言い換えの意味を扱い、アプリは原文・引用・権限・履歴と利用上限を管理します。関連話題をまとめても一件ずつの意見は残り、職員は元の発言を開いて判断できます。
- **対話・案内・整理でモデルを使い分ける。** 推奨構成では通常対話と意図判定にSol low、案内本文にSol medium、Agenticの根拠判定にLuna lowを使います。管理者は次の会話に使うモデル、推論強度、検索方式を選べます。任意の意味的グルーピングではEmbeddingGemmaで候補を絞り、曖昧な候補をSolで判定します。[実AIの設定と工程別モデル](docs/real-ai-setup.md)
- **止まった際に、どこから調べるかが分かる。** 「運用状況」で資料の期限やWorkerの滞留を確認できます。LLMOpsは検索・生成・抽出ごとの状態と時間を記録し、案内を保留したケースと処理障害を区別します。[運用状況の読み方](docs/llmops.md)

単一施設での運用を想定し、AWSではAPI、PostgreSQL、Worker、ローカルモデルを専用EC2に配置しました。受信ポートを閉じ、許可した端末からSSMとHTTPSでつなぐ非公開試験です。終了した会話をWorker再起動後に処理し、S3バックアップを独立DBへ復元できることを確認しました。[AWS構成と配備手順](docs/aws-deployment.md) · [運用試験の記録](deploy/aws/validation.md)

## 試してみる

Docker Engine 28以降とDocker Compose 2.24.4以降を使います。基本構成は架空データ用の模擬AIで、APIキーは不要です。

1. [Bash／PowerShellの初回手順](docs/docker-compose.md#初回の準備と起動)に沿ってDB用の秘密ファイルを作ります。
2. 起動し、施設と管理者を登録します。パスワードは対話入力です。

```bash
docker compose up --build -d --wait
docker compose exec api python /app/docker/run.py python -m backend.app.staff_admin bootstrap \
  --facility-id demo-park --facility-name '架空のみはらし公園' \
  --username demo-admin --display-name '試用管理者'
```

3. [職員画面](http://127.0.0.1:8066/admin/results)でログインし、「調査の準備」で収集を始めます。「収集設定（上級）」の「来訪者への案内」から調査のリンクを開きます。
4. 来訪者画面の「はじめる」から「会話例で試す」を選び、発言を送って会話を終了します。Workerの処理後、「意見」から「来訪者の発言」を確認できます。`docker compose stop` で停止、`docker compose start` でデータを引き継いで再開します。

実AIには運用者自身のキーと利用上限を設定します。音声認識、読み上げ、施設独自のVRMは運用環境に合わせて選べます。[実AIの導入](docs/real-ai-setup.md) · [音声とVRMの設定](docs/stt-configuration.md) · [単一施設の運用と復旧](docs/single-facility-operations.md)

## 技術資料と評価

| 読みたい内容 | 参照先 |
| --- | --- |
| システムと実装 | [アーキテクチャ](docs/architecture.md) · [API契約](docs/api-contract.md) |
| 実AIでの会話と検証 | [ケーススタディ](docs/evaluation/final-case-study/README.md) · [モデル、検索、音声の評価一覧](docs/evaluation/README.md) |
| 管理者の運用 | [LLMOps](docs/llmops.md) · [非公開AWS試験](deploy/aws/validation.md) |
| 配布物と素材 | [ライセンス・第三者素材](docs/third-party-notices.md) · [画面の撮影条件](docs/screenshots/README.md) |

## これから

次は、実際の施設資料で案内の保留を見直しながら、来訪者が声を届けやすいか、職員が改善に使えるかを確かめます。騒音や複数端末を含む導入条件、復旧に必要な時間も評価します。

同じ案内役と声のやり取りを続けられるよう、リアルタイム音声を別途試作しました。施設の情報を確認してから聞き取りやすい音声で届けるには、音声照合と待ち時間に課題が残り、正式採用は保留しています。[試作方式と判断の経緯](docs/evaluation/realtime-voice-research.md) · [ロードマップ](docs/roadmap.md)
