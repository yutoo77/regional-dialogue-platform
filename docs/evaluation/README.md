# 検証と評価

## 公開版で再現できる検証

GitHub Actionsの `Local application checks` はPostgreSQLを使うバックエンド試験、評価ケースの事前検査、公開資料のチェックサム照合、型チェックとビルド、Playwright、Docker Composeの模擬AIを使った起動と整理処理を確認します。起動手順は[Docker Compose](../docker-compose.md)にあります。

依存関係を準備した環境では、リポジトリルートから以下を実行できます。

```bash
python -m pytest -q
python -m evaluation.cli preflight
python scripts/verify-published-evidence.py
```

固定された架空データでRAG、対話、抽出を比較するときは [Applied AI評価](applied-ai-v1.md) を参照してください。模擬AIの確認と、実モデルを使った測定は別の結果として扱います。上の確認にAPIキーや外部AIへの送信は不要です。

## 一次記録から収録した結果

| 資料 | 収録内容 |
| --- | --- |
| [提出版の実AIケーススタディ](final-case-study/README.md) | 架空施設でのHybrid／Agentic各1会話。12ターン、10件の意見・問い合わせと12件の引用、資料不足の保留、関連付け判定。 |
| [役割別のモデル比較](orchestration-live-2026-11-30/README.md) | LunaとSolの117条件。ルーティング、根拠付き案内、抽出、要約、意味判定の測定条件と出力例。 |
| [対話品質・案内の根拠確認](final-quality-2026-11-30/README.md) | 固定出力に対する根拠検査の再検査と、実モデルを使った統合試行。 |
| [対話方針の比較](character-naturalness-2026-11-30/README.md) | Character v4と候補方式を、各3会話・5発言で比較。 |
| [CPU音声認識](stt-cpu-final.md) · [GPU音声認識](stt-gpu-final.md) | 合成音声によるモデル・計算方式の比較。CERと準備済みモデルの処理時間。 |
| [リアルタイム音声対話の技術検証](realtime-voice-research.md) | 方式ごとの発話・案内・再生比較と、通常機能への採用判断。 |
| [AWSの非公開運用試験](../../deploy/aws/validation.md#aws東京での非公開運用試験) | HTTPSからWorker、実AI、音声、S3による復元までの観測結果。 |
| [画面と撮影条件](../screenshots/README.md) | 架空データによる模擬AIの操作例と、実モデル試行の保存結果。 |

公開資料は架空データの会話、実験条件、測定値、失敗例からなる抄録です。チェックサムは公開した資料と評価ケースの内容を照合します。私有の開発履歴では実行識別子や台帳を含む原ログと、過去のGitオブジェクトに対する検査を保管しています。公開版の試験は現在のファイルだけで実行できます。

この評価で扱った入力は架空施設と合成素材です。施設での実測や物理端末での受入評価は、導入条件に合わせて実施します。

テスト用の[保存済み応答16件](fixtures/archived-provider-outputs.json)は、架空施設での評価から処理種別と応答だけを取り出したものです。応答の内容を保ったまま、公開版の互換性チェックに使用します。
