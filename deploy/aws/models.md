# AWS試験ノードのローカルモデル

試験ノードのLinux x86_64で、Whisper SmallはCPU・int8、EmbeddingGemmaはOllama、読み上げはVOICEVOX CPUを使います。ローカルとAWSで、短い合成音声の読み上げ・認識と、Embeddingの停止・復帰を測定しました。複数端末での実音声と実LLMの同時利用には、別の負荷試験が必要です。 [AWS実測](validation.md#aws上のローカルモデル) · [ローカルSTTの測定条件](../../docs/evaluation/stt-cpu-final.md) · [Embeddingの回復試験](../../docs/evaluation/operations-final/embedding-reliability.md)

- **Whisper Small** はSystran提供のCTranslate2変換済み多言語モデルをMITライセンスのモデルリポジトリから取得します。4ファイルをリビジョンとSHA-256で照合し、APIに読み取り専用でマウントします。 [配布元の固定版](https://huggingface.co/Systran/faster-whisper-small/tree/536b0662742c02347bc0e980a01041f333bce120)
- **EmbeddingGemma** は公式Ollamaレジストリの `embeddinggemma:latest` を使います。タグのマニフェストと各ファイルのSHA-256を照合します。使用条件はGemmaの規約に従います。 [モデルと配布タグ](https://ollama.com/library/embeddinggemma/tags) · [Gemma利用条件](https://ai.google.dev/gemma/terms)
- **VOICEVOX** は公式のCPUコンテナを取得します。試験利用前に話者と利用条件を確認し、使用した音声にVOICEVOXと話者の規約に従ったクレジットを付けます。 [公式イメージ](https://github.com/VOICEVOX/voicevox_engine/pkgs/container/voicevox_engine) · [利用規約](https://voicevox.hiroshiba.jp/term/)
- Ollama、VOICEVOX、ソケット中継に使うCaddyのイメージを `models.env` のタグとOCIダイジェストで固定しています。更新時は公式配布元でダイジェストとCPU動作を再確認します。 [Ollamaの配布元](https://github.com/ollama/ollama/releases/tag/v0.40.19) · [Caddyの配布元](https://github.com/caddyserver/caddy-docker)

## モデルの準備

配備専用ノードのリポジトリのルートで実行します。初回はモデルファイル約1.1 GBに加えて、音声・検索ランタイムのコンテナを正規配布元から取得します。APIキーは不要です。取得済みファイルが一致すれば再利用します。

```bash
sudo bash deploy/aws/prepare-models.sh
```

モデルとUnixソケットは既定で `/var/lib/rdp-aws` に置きます。専用の別パスを使う場合は `RDP_AWS_STATE_DIR` を準備・起動時に揃えます。ソケットディレクトリはRDPの実行UID 10001が使います。HTTPSの初期設定を済ませ、基礎構成にモデルを加えて起動します。

```bash
sudo bash deploy/aws/rdp.sh init
sudo env RDP_AWS_LOCAL_ENGINES=1 RDP_AWS_SPEECH=1 bash deploy/aws/rdp.sh up demo
```

`RDP_AWS_LOCAL_ENGINES=1` でEmbeddingGemma・VOICEVOX・関連話題整理を、`RDP_AWS_SPEECH=1` でWhisperを追加します。承認済みの有料LLMと組み合わせる場合は同じフラグを `up real` に渡します。 [有料LLM設定と利用台帳](../../docs/real-ai-setup.md)

モデル用のDocker内部ネットワークからCaddyのUnixソケットを経由し、既存のプロキシがAPIとWorkerのループバックで応答を受けます。Ollama／VOICEVOXのポート公開は設定しません。運用時のOllamaはローカルの読み取り専用マウントからモデルを読み込みます。ソケット中継はモデル取得、管理、設定変更のAPIを転送しません。 [既存のプロキシ構成](../../docs/docker-compose.md#httpsと音声検索サービス) · [CaddyのUnixソケット](https://caddyserver.com/docs/caddyfile/directives/bind)

## 動作確認

- `rdp.sh compose MODE ps` の `rdp-engine-sockets` の状態を確認します。ヘルスチェックは2つのソケットを経由し、EmbeddingGemmaのタグとVOICEVOXのバージョンを確認します。
- HTTPSで `/api/speech/status` を確認し、架空の合成音声でSTT、試験の短い台本でVOICEVOXを一度ずつ実行します。ブラウザの許可と実マイクは別に評価します。 [音声入力と診断](../../docs/stt-configuration.md)
- 架空施設の資料を問い合わせ、Hybrid検索の索引準備中と準備済みの結果を比較します。Embeddingを停止した試験ではBM25へのフォールバックを確認し、Workerの関連話題整理が再開するまでの時間を記録します。
- 同じ合成音声と資料で、準備直後とウォーム時のSTT・検索・読み上げの完了時間を分けます。余裕がある場合は、来訪者2人と職員1人の並行操作で待ち時間と最大メモリを再計測します。
