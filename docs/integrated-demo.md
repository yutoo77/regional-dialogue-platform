# RDPの日常利用と運用

Windowsでの日常操作は、FastAPIとWeb画面を8065番に起動し、WSL Ubuntuの専用PostgreSQL 18（55435番）へ接続します。来訪者、職員、管理者は同じAPIを使い、整理処理はAPI内の組み込みWorkerが担当します。別のPCで同じ構成を再現したり独立Workerを使ったりする場合は[Docker Composeの手順](docker-compose.md)を参照してください。

## 起動と終了

Windowsで展開したフォルダーの直下から実行します。Python 3.12、Node.js 24系、WSL Ubuntuに導入済みのPostgreSQL 18が必要です。

```powershell
.\scripts\rdp.ps1 prepare
.\scripts\rdp.ps1 start
.\scripts\rdp.ps1 status
.\scripts\rdp.ps1 stop
.\scripts\rdp.ps1 restart
```

`prepare` は依存関係と架空の施設・調査・ログインを準備します。毎日は `start` から始められます。最新版の画面をビルドしてから、8065番をループバックに起動します。状態表示には接続、モード、URL、VOICEVOX、ローカルSTTを表示します。停止時は起動時の識別子を照合し、対象のRDPだけに終了を通知します。

PostgreSQLも停止する場合は `stop -StopDatabase` を指定します。既存の接続があるとDBの停止を断ります。次の `start` で専用PostgreSQLを再起動します。開発試験や別の接続が動いている間は通常の `stop` を使います。

| 画面 | URL |
| --- | --- |
| 来訪者 | <http://127.0.0.1:8065/visit> |
| 職員の意見 | <http://127.0.0.1:8065/admin/results> |
| 対応 | <http://127.0.0.1:8065/admin/insights> |
| 管理者の調査準備 | <http://127.0.0.1:8065/admin/start> |
| 端末の音声・VRM | <http://127.0.0.1:8065/admin/device> |

実行時ファイルは `.local/rdp-integrated-2026-11-18/` にあります。架空のログインは `session.json` 内です。Viewerは閲覧、Editorは訂正・対応、Adminは調査と施設の設定を操作できます。ログイン状態や音声などを分けて試すには、別のブラウザプロファイルやInPrivateウィンドウを使います。

## Windowsで模擬データと音声を試す

この起動方法では、専用データベースに架空の施設と調査を用意し、保存済みの会話例で来訪者から職員までの流れを確認できます。音声を追加する場合は[音声入力の準備](stt-configuration.md)を参照してください。

別途実AIを準備する場合は、[新しい配備先での実AI設定](real-ai-setup.md)に沿って独立したCompose環境を用意します。施設用のAPIキーと利用台帳を準備し、工程別モデルと検索方式を選べます。実モデルの評価結果は[提出版のケーススタディ](evaluation/final-case-study/README.md)で読めます。

## 業務フローと音声

1. 展示館のEditorで「意見」を開きます。別のブラウザセッションで来訪者の展示館を選び、「はじめる」を押します。「会話例で試す」で「星座模型への好評とエレベーター案内の課題」を選び、「この会話例を入力」で2つの発言を送ります。
2. 終了すると職員画面に整理中・新着が反映されます。「展示体験」「案内」から引用を開き、「訂正する」や「対応に追加」を試せます。Adminでは調査の作成と掲載、資料、案内役、分類、職員権限を確認できます。
3. 音声は `status` と「端末設定」で確認します。ローカルSTTの `STT_MODEL_PATH` と `STT_PYTHON_PATH`、許諾済みVRMを登録した `RDP_GUIDE_ASSET_DIR` を、必要に応じてローカルの `audio.json` に指定します。VOICEVOX Engineは既定の50021番に接続します。アプリを止めても共有のVOICEVOX Engineは稼働します。
4. 物理端末では、マイクの許可・拒否、録音、認識文の修正と送信、スピーカーでの聴取、読み上げ中断、次の来訪者への切替を確認します。文字入力の復帰と職員画面の原文も確認します。

## 保存・復旧と2台構成

- 回帰試験は専用の `_test` DBと一時SQLiteを使います。日常データと実LLM原本を試験の書き込み先にしません。停止後もPostgreSQLと実LLMの原本・費用台帳は保管します。
- 専用PostgreSQLのダンプ、チェックサム、別DBへの復元演習は[単一施設の運用手順](single-facility-operations.md#postgresqlのバックアップと復元演習)を使います。実データを入れる前に保管先の暗号化、定期化、保持期間、元の会話・引用・派生データの削除手順を決めます。
- 別PCから使う場合は、承認された到達範囲と信頼されたHTTPSを準備し、Secure Cookie、施設別認証、マイク権限、切断からの復帰を両端末で確認します。手順は[施設内の2台での接続](single-facility-operations.md#2台での接続)にまとめています。
