# Regional Dialogue Platform（RDP）

科学館や公園で、来訪者が案内役に体験や困りごとを話し、職員がその声を施設の改善に活かすためのWebアプリです。共通のサーバーに来訪者端末と職員端末が接続する、単一施設での運用を想定しています。地域科学研究所でのインターンシップで開発し、成果物として提出しました。

来訪者は文字やマイクで話し、施設資料に基づく案内を受けられます。職員は届いた声を評価や話題から探し、原文を確認して、必要なときに訂正や対応を記録できます。一件ずつ承認しなくても、根拠が確認できた声は集計に反映されます。

![来訪者が案内役と会話する画面](docs/screenshots/final-handoff/visitor.png)

架空の星舟科学館と模擬AIを使った来訪者画面です。案内の出典は会話から開けます。鳥型キャラクターはRDPの標準ガイドです。

| 職員が声を探す | 管理者がAIを設定する |
| --- | --- |
| [![職員の意見一覧](docs/screenshots/final-pdf-materials/real-staff-opinions.png)](docs/screenshots/final-pdf-materials/real-staff-opinions.png) | [![対話モデル・推論強度・検索方式の設定](docs/screenshots/final-pdf-materials/admin-ai-agentic-preview.png)](docs/screenshots/final-pdf-materials/admin-ai-agentic-preview.png) |
| 架空の青波科学館で実AIが整理した意見。 [傾向](docs/screenshots/final-pdf-materials/real-staff-trends.png) · [訂正前後の原文](docs/screenshots/final-pdf-materials/real-staff-corrected-source.png) | 対話モデル、推論強度、検索方式を選ぶ操作例。 [根拠資料](docs/screenshots/final-pdf-materials/admin-knowledge.png) · [案内役](docs/screenshots/final-pdf-materials/admin-guide.png) |

[全画面と撮影条件](docs/screenshots/README.md) · [起動手順](#起動方法)

## 利用の流れ

1. 管理者が職員メニューの「収集を始める」から架空の調査を作り、収集内容を確かめます。「収集設定（上級）」で調査を選び、「来訪者への案内」から来訪者用リンクを開きます。
2. 来訪者は「会話と保存について」を確認し、「はじめる」を押します。基本Composeでは会話開始後に「会話例で試す」から登録済みの架空事例を使えます。文字入力や、端末で利用できる場合はマイク入力も選べます。文字起こしを確認・編集してから、紙飛行機のボタンで送信します。
3. 「終了」で会話を閉じると整理が始まります。職員は「意見」で評価や話題を選び、個別意見から該当する原文に進めます。必要な声を訂正し、「対応」で改善検討を記録できます。「傾向」の集計は保存データから計算し、自動作成した文章がある場合は「意見の要約」から読めます。

## 対話から改善までの処理フロー

~~~mermaid
flowchart LR
  V["文字入力・音声認識の下書き"] --> S["送信した発言を先に保存"]
  S --> D["対話と意図判定"]
  D -->|"施設案内が必要"| R["現行資料を検索"]
  R --> G["根拠を照合した案内"]
  D -->|"通常の会話"| T["画面・読み上げ・案内役の動き"]
  G --> T
  S -->|"会話終了"| W["永続ジョブ・独立Worker"]
  W --> O["意見抽出・原文と引用の検査"]
  O --> A["評価・集計・関連話題"]
  A --> F["職員が原文確認・訂正・対応"]
~~~

React／TypeScriptとFastAPIを使用し、ComposeではCaddyが同一オリジンで画面とAPIを配信します。PostgreSQLに原文・収集設定の版・ジョブ・意見の改訂を保存します。AIは意図、根拠、意見の意味を扱い、アプリは施設と権限、原文、引用、改訂、処理状態、利用上限を扱います。 [アーキテクチャ](docs/architecture.md) · [API契約](docs/api-contract.md)

## システム構成と技術的な工夫

| 機能 | 実装 |
| --- | --- |
| 根拠・出典の検査 | 施設・資料版・有効期間で絞り、引用を原文と照合します。場所や時刻、予約条件などを検査し、確認できる資料文の提示や回答保留へ切り替えます。 |
| 会話と整理の分離 | FastAPIが発言を先に保存し、会話終了時に永続ジョブを登録します。独立Workerが原子的に取得し、リースと実行トークンで競合を制御します。 |
| 原文・改訂・権限 | PostgreSQLに来訪者原文、抽出結果、逐語引用、訂正履歴を保存します。職員の閲覧・編集・管理権限と施設スコープをAPIで検査します。 |
| 音声と3D | マイクから編集可能な下書きを作り、送信は来訪者が確定します。faster-whisper、VOICEVOX、Three.js／VRMを構成に応じて利用できます。 |

### 推奨の実AI構成

| 工程 | 構成・理由 |
| --- | --- |
| 通常対話と統合ルーティング | **GPT-6.2 Sol／low・Character v4**。必要な場面では意図判定と返答を1要求にまとめ、発言や会話の流れに合った反応を生成します。 |
| 施設案内 | **Hybrid RAG・Sol／medium**。日本語文字2-gramのBM25とEmbeddingGemmaのコサイン類似度をRRFで統合。Ollamaに接続できない場合や索引の準備中はBM25を使用します。出典を照合し、重要な事実を検証できない候補は資料文または案内保留に切り替えます。 |
| Agenticの根拠判定 | **GPT-6 Luna／low**。根拠が不足した場合、検索語や方法を変えて最大1回再検索します。愛称などを使う施設向けの選択肢です。 |
| 意見抽出・文章要約 | **Sol／low**。Workerが抽出し、引用と来訪者原文を照合します。文章要約は別途有効化し、抽出完了や職員訂正後に更新します。 |
| 意味的グルーピング | **EmbeddingGemma＋Sol／medium**。意味の近い候補から、同じ具体的な課題かを判定します。元の意見と評価を保持し、職員の調整を優先します。 |

管理者の「案内役の設定 → 詳細設定 → 対話AI」でLuna／Sol、推論強度、Hybrid／Agenticを選べます。利用できる項目は起動構成に従い、保存した変更は施設の次の会話から適用されます。Composeで意味的グルーピングを使うには、Embedding用のプロファイルと明示設定が必要です。[実AIの起動設定](docs/real-ai-setup.md) · [管理者設定](docs/final-adjustments.md)

## 実際の事例と評価

- **最終版の実AI試行**。架空の青波科学館で実LLM・実Embeddingを使い、2人分の会話を各6発言ずつ処理しました。Agenticは「星見ラウンジ」が休憩所の愛称であると出典付きで案内し、資料にない椅子の脚数は再検索後に保留しました。10件の意見・問い合わせを整理し、12件すべての引用が来訪者原文と一致しました。[会話全文・出典・抽出](docs/evaluation/final-case-study/README.md) · [同じ保存結果の画面](docs/screenshots/README.md#職員)
- **関連話題**。最終試行ではSolが候補5件を判定し、共通する話題または判断保留として扱い、自動グループは作りませんでした。座席への2件の要望は個別に保存されました。前段の別の実モデル統合評価では、座れる場所と腰を下ろせる椅子への2件が「腰を下ろせる休憩場所」に関連付けられました。[最終試行の判定](docs/evaluation/final-case-study/README.md#関連話題) · [前段のグルーピング](docs/evaluation/orchestration-live-2026-11-30/dialogues.md)

| 比較 | 評価結果と条件 |
| --- | --- |
| Luna／Sol・117条件 | 通常対話や抽出等の架空ケースを役割ごとに比較。Context・lowの指示語等を含む8件で、期待ルートはLuna 7/8、Sol 8/8。後続の会話比較ではCharacter v4を採用。 [比較方法と失敗例](docs/evaluation/orchestration-live-2026-11-30/README.md) · [複数ターンの対話比較](docs/evaluation/character-naturalness-2026-11-30/README.md) |
| Hybrid／Agenticと根拠 | 同じ愛称の質問でHybridは保留2/2、Agenticは資料に沿った案内6/6。保存済み出力の再検査では、通常Hybridの言い換え受理が1/11から9/11に改善。 [条件と再検査](docs/evaluation/final-quality-2026-11-30/README.md) |
| 意味判定 | あらかじめ候補を提示した固定条件で24/24が期待と一致。候補取得から始める実運用の分類精度はこの値では分かりません。 [候補選択・判定・統合評価](docs/evaluation/orchestration-live-2026-11-30/README.md#抽出話題整理要約) |
| 音声認識 | 日本語合成音声8本で、CPU SmallはCER 12.66%／中央値1.95秒、Mediumは15.19%／6.63秒、Turboは6.96%／9.53秒。WindowsネイティブのTurbo CUDA・int8_float16は6.96%／1.84秒。中央値はモデル準備済みの認識時間です。 [CPU比較](docs/evaluation/stt-cpu-final.md) · [GPU比較](docs/evaluation/stt-gpu-final.md) |

## 管理者の運用と分析

「運用状況」から期限切れの資料や滞留した意見整理を開けます。「処理履歴」は失敗・保留の理由と同じ会話の後続処理を、「利用状況」は期間内の応答時間、工程別・モデル別の遅さ、使用量、費用を調べる入口です。個別の工程は開始位置と長さで表示し、検索と応答生成がいつ起きたかを追えます。

![運用状況から期限切れの案内資料を確認する。架空施設のデモ](docs/screenshots/ops-ui-polish/01-overview-desktop.png)

架空の2会話で、通常対話、出典付きの施設案内、Agentic RAGの再検索と資料不足時の保留、独立Workerによる抽出・関連付け・要約を実行しました。施設全体のモデル利用14件は利用台帳と一致しました。愛称で尋ねた利用時間の1件は、資料に記載があっても回答を保留しました。 [実API統合試験](docs/evaluation/operations-final/real-api.md) · [PC・390pxの最新画面](docs/screenshots/ops-ui-polish/README.md)

一覧を開くだけでも全工程をアプリへ転送していたことが、読み出し時間の比較から分かりました。架空の1施設・7日分の29,400工程で、一覧の集計は中央値410 msから38 msに短縮しました。利用状況では範囲内の全記録を分析対象にしています。 [実画面・測定条件・検証の区分](docs/evaluation/operations-final/README.md) · [起動と操作](docs/llmops.md)

## 起動方法

**Docker Engine 28以降とDocker Compose 2.24.4以降**を用意します。リポジトリのルートでDB用の秘密ファイルを作り、基本構成を起動してください。デモにAPIキーは不要です。 [Bash／PowerShellの初回起動コマンド](docs/docker-compose.md#初回の準備と起動)

```bash
docker compose up --build -d --wait
docker compose exec api python /app/docker/run.py python -m backend.app.staff_admin bootstrap \
  --facility-id demo-park --facility-name '架空のみはらし公園' \
  --username demo-admin --display-name '試用管理者'
```

1. [職員画面](http://127.0.0.1:8066/admin/results)で `demo-admin` と設定したパスワードを入力します。「調査の準備」で収集を始め、「収集設定（上級）」の「来訪者への案内」から専用リンクを開きます。
2. 来訪者画面で「はじめる」から「会話例で試す」を選び、架空の発言を送って会話を終了します。独立Workerの処理後、「意見」から「来訪者の発言」を確認できます。
3. `docker compose stop` で停止し、`docker compose start` で保存済みデータを引き継いで再開できます。

実AIではAPIの接続・利用上限・台帳を用意し、必要なプロファイルを追加します。音声認識の標準構成はfaster-whisper Small／CPU／int8です。対応するWindows GPUではTurbo／CUDA／int8_float16を選べます。 [実AI導入](docs/real-ai-setup.md) · [音声認識・読み上げ・VRMの設定](docs/stt-configuration.md)

## 詳細技術資料

- 施設管理者の運用状況、記録の見方、キー不要の回帰評価。 [運用とAI処理の観測](docs/llmops.md)
- 設計、処理の境界、API。 [アーキテクチャ](docs/architecture.md) · [API契約](docs/api-contract.md)
- 新規環境の確認、再現できる試験、架空施設での実モデル評価。 [検証と評価](docs/evaluation/README.md)
- 単一施設のHTTPS、権限、バックアップ・復元。 [運用手順](docs/single-facility-operations.md)
- 配布する素材、ライブラリの著作権表示、運用時に用意するモデル。 [ライセンス・第三者素材](docs/third-party-notices.md)

## 今後の開発

実施設での案内、騒音下のマイク、保存・削除の運用は導入先で評価する段階です。今後は同じ声でのリアルタイム音声対話とAWS配備を検討しています。 [ロードマップ](docs/roadmap.md)
