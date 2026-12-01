# Docker Composeで起動する

Docker Engine 28以降、Docker Compose 2.24.4以降を使います。WindowsではDocker DesktopのLinuxコンテナ、またはWSL上のDocker Engineで動かせます。日常のローカル起動とは別のPostgreSQLボリュームを作ります。初期設定は架空データ用の模擬AIです。

製品ビルドはフロントエンドに `package-lock.json`、APIとWorkerにCIと同じ `backend/requirements.lock.txt` を使用します。APIとWorkerは同じ定義から別タグのイメージを作成します。

## 初回の準備と起動

リポジトリ直下の `.local/compose/` に、`db-admin-password` と `db-app-password` の2ファイルを作ります。それぞれ異なる、十分に長いランダムなパスワードを1行で保存します。例はBashです。

```bash
umask 077
mkdir -p .local/compose
chmod 0700 .local/compose
for secret in db-admin-password db-app-password; do
  path=".local/compose/$secret"
  if [ ! -e "$path" ]; then
    openssl rand -hex 32 > "$path"
    chmod 0444 "$path"
  fi
done
docker compose up --build -d --wait
docker compose ps
```

Composeはファイルの所有権とモードを引き継ぎます。アプリとCaddyはUID 10001で動くため、Linuxでは外部から辿れない `0700` のディレクトリに秘密を置き、コンテナに個別にマウントするファイルを `0444` にします。Windowsでは作成先のアクセス権を自分と管理者に制限し、Docker Desktopから読み取れることを確認します。既にある秘密ファイルは再生成せず保管してください。保存場所を変えるときは `RDP_COMPOSE_DB_ADMIN_SECRET` と `RDP_COMPOSE_DB_APP_SECRET` に元ファイルの絶対パスを指定します。

PowerShell 7では、`.local/compose` を用意してWindowsのフォルダーのセキュリティ設定でアクセスを制限してから実行します。

```powershell
$rdpSecretFolder = (Resolve-Path .local/compose).Path
foreach ($rdpSecretName in 'db-admin-password', 'db-app-password') {
    $rdpSecretPath = Join-Path $rdpSecretFolder $rdpSecretName
    if (-not (Test-Path -LiteralPath $rdpSecretPath)) {
        [IO.File]::WriteAllText($rdpSecretPath, [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(32)))
    }
}
docker compose up --build -d --wait
```

| 用途 | 開く場所 |
| --- | --- |
| 来訪者 | `http://127.0.0.1:8066/visit` |
| 職員・管理者 | `http://127.0.0.1:8066/admin/results` |
| API・DBの接続状態 | `http://127.0.0.1:8066/api/health` |

`RDP_COMPOSE_PORT` でブラウザ用ポートを変更できます。初回は次のコマンドで施設と最初の管理者を登録します。パスワードは対話入力です。

```bash
docker compose exec api python /app/docker/run.py python -m backend.app.staff_admin bootstrap \
  --facility-id test-hall --facility-name '架空の展示館' \
  --username hall-admin --display-name '展示館 管理者'
```

管理者で職員画面へ入ったら「調査の準備」で目的を入力します。「収集設定（上級）」で対象を選び、「来訪者への案内」から専用リンクを確認します。`/visit` の調査一覧に出す場合は、同じ場所の「来訪者向け一覧」で掲載に切り替えます。職員アカウントは役割ごとに管理画面で追加できます。

## 構成・停止・復旧

- `web` のCaddyがブラウザからの同一オリジン通信を受け、`api` と共有するネットワーク名前空間のループバックへ転送します。FastAPIは同じビルドの画面・静的アセットを配信します。既定のホスト側公開は `127.0.0.1:8066` です。
- `db` は内部ネットワーク専用です。`postgres` は初期構築用で、APIとWorkerはDBを所有する非管理者ロール `rdp` を使います。PostgreSQL 18の永続領域は `postgres_data` ボリュームです。番号付きマイグレーションは起動時にチェックサムを照合し、PostgreSQLのアドバイザリロック内で適用します。
- `RDP_JOB_WORKER=external` のAPIは会話を保存し、ジョブを登録します。独立Workerが一件ずつ取得し、既存の原子的なclaim・実行トークン・リースを用いて抽出・整理します。旧来の同期 `/finish` もこのモードでは受付結果を返します。中断した処理はリース満了後に失敗として残り、自動で有料リクエストを再送しません。Windowsの通常起動は既定の `embedded` を使用します。`disabled` は `AI_GENERATION_ENABLED=false` と組み合わせる閲覧専用設定です。
- `docker compose stop` で停止し、`docker compose start` で再開します。`docker compose restart` は稼働中の構成を再起動します。環境変数やイメージを変えた後は `docker compose up --build -d --wait` で反映します。停止やコンテナの作り直しでDBは残ります。データの保全・復旧は[単一施設の運用手順](single-facility-operations.md)を参照してください。
- `docker compose ps` でWeb・DB・API・Workerの状態を確認します。WebのプローブはCaddy経由で `/api/health` を取得します。Workerのヘルスチェックは直近6分間にDB確認またはジョブ処理を完了できたかを見ます。AI生成停止時もDB接続を確認します。再試行の可否は職員画面の整理状態、または職員セッションで `/api/jobs` を確認します。
- 模擬AIで新規の会話・整理を止めるときは `RDP_COMPOSE_GENERATION_ENABLED=false docker compose up -d --wait` を使います。PowerShellでは `$env:RDP_COMPOSE_GENERATION_ENABLED = 'false'` を設定してから `docker compose up -d --wait` を実行します。APIとWorkerの両方が閲覧・保存済みジョブの保持に切り替わります。再開時は同じ変数を `true` にして再度実行します。

## HTTPSと音声・検索サービス

施設のHTTPS接続は、承認されたホスト名、待ち受けIP、端末から信頼されるPEM証明書と秘密鍵を準備して、`docker compose -f compose.yaml -f compose.https.yaml up -d --wait` で有効にします。`RDP_HTTPS_HOST` はホスト名だけ、`RDP_HTTPS_CERT` と `RDP_HTTPS_KEY` はファイルの絶対パスです。`RDP_HTTPS_BIND` の既定値はループバックです。秘密鍵もDBの秘密ファイルと同じ扱いでCaddyがマウントできるようにします。職員・来訪者は `https://<承認済みホスト名>:8066` を使います。この設定ではAPIがHTTPSオリジンとSecure Cookieを要求し、Caddyは転送元情報を実際の接続から設定します。コンテナのHTTPSプローブは内部経路を確認します。起動後は端末のブラウザでも証明書の信頼と `/api/health` を確認してください。

既定イメージは文字入力・ブラウザ読み上げ・代替キャラクターで起動します。必要な機能ごとに次の設定を追加できます。

| 使う機能 | 追加する設定 |
| --- | --- |
| サーバー音声認識 | `-f compose.stt.yaml`。`RDP_COMPOSE_STT_MODEL_DIR` は変換済みの `model.bin` と設定・トークナイザーを含む取得済みフォルダーです。APIだけにLinuxのfaster-whisper依存を追加し、モデルを読み取り専用でマウントします。`STT_LANGUAGE`、`STT_BEAM_SIZE`、`STT_VAD_FILTER` は [音声認識の設定](stt-configuration.md) を参照してください。 |
| VOICEVOX | `-f compose.host-services.yaml --profile voicevox`。既定の接続先はDocker Desktopから届く承認済みの `http://host.docker.internal:50021` です。ホストのポートを変更した場合は `RDP_COMPOSE_VOICEVOX_UPSTREAM` に同じホスト名で指定します。 |
| EmbeddingGemma | `-f compose.host-services.yaml --profile embeddings` と `RDP_COMPOSE_KNOWLEDGE_SEARCH=hybrid`。承認済みの既存Ollamaを使います。既定は `http://host.docker.internal:11434` と `embeddinggemma:latest` です。ホストのポートを変更した場合は `RDP_COMPOSE_OLLAMA_UPSTREAM` に同じホスト名で指定し、取得済みのモデル名は `RDP_COMPOSE_EMBEDDING_MODEL` で指定します。 |
| 意見の類似話題の候補 | `-f compose.host-services.yaml --profile semantic-topics` と `RDP_COMPOSE_SEMANTIC_TOPICS=true`。独立Workerが同じローカルEmbeddingGemmaへ接続します。施設・調査・収集設定の版ごとに対象を絞ります。 |
| 施設別VRM | `-f compose.vrm.yaml`。`RDP_COMPOSE_VRM_DIR` に許諾済みの `.vrm` と施設ID・SHA-256を記した `manifest.json` を置きます。管理者が案内役設定で施設の素材を選びます。 |

```bash
docker compose -f compose.yaml -f compose.stt.yaml -f compose.vrm.yaml \
  -f compose.host-services.yaml --profile voicevox --profile embeddings up --build -d --wait
```

音声・検索・類似話題用の各プロキシは、接続するAPIまたはWorkerと同じネットワーク名前空間内の `127.0.0.1` だけで待ち受け、RDPが使うエンジンAPIだけを中継します。エンジンの管理・モデル取得用APIは中継を許可していません。DBと各エンジンのポート設定を増やす必要はありません。上流には運用者が接続を承認した自前のエンジンを指定してください。エンジンAPIは閉じたホスト内経路で使います。 [Docker Desktopのホスト接続](https://docs.docker.com/desktop/features/networking/#i-want-to-connect-from-a-container-to-a-service-on-the-host)

ネイティブWSLのNAT構成では、Windowsのループバックはコンテナから直接使えません。承認済みのホスト側中継で `voicevox.sock` と `ollama.sock` を提供する場合は、`RDP_COMPOSE_HOST_SOCKET_DIR` に専用のディレクトリを置き、`compose.host-sockets.yaml` を `compose.host-services.yaml` の後に読み込みます。ソケットはプロキシのUID 10001だけと承認されたホスト運用者が接続できる権限にします。オプションの経路を使わない場合は、既存のWindowsローカル起動で音声サービスを利用できます。 [WSLのネットワーク構成](https://learn.microsoft.com/windows/wsl/networking)

起動後は `/api/speech/status` と端末設定に出るSTT・VOICEVOX状態を確認します。ローカルSTTと同意が揃う環境に限り `RDP_ACOUSTIC_PACING=1` で[話速の補助](voice-pacing.md)を試せます。検索方式は `RDP_COMPOSE_KNOWLEDGE_SEARCH=legacy|hybrid|agentic` で選びます。Ollamaを使えないHybrid検索ではBM25を使用します。Agenticの根拠判定は実LLM設定で有効になります。モデル重みは起動時に取得しません。

曖昧な話題をモデルで比較する場合は、類似話題を有効にし `RDP_COMPOSE_SEMANTIC_TOPIC_JUDGE=llm` を使います。実LLM用Composeの判定方式の初期値は `llm` で、類似話題機能の初期値はオフです。共有の利用台帳と許可済みの実LLM設定を用意してください。新規・改訂された候補に適用し、職員が調整した話題を保護します。`RDP_COMPOSE_DIALOGUE_STYLE` で統合対話の方針を変更でき、実LLM用Composeの初期値は `character` です。工程別のモデル・推論強度は[環境変数テンプレート](../.env.example)を参照して非公開の実LLM設定ファイルに指定します。 [対話方式の比較](evaluation/final-quality-2026-11-30/README.md) · [実比較とモデルの役割](evaluation/orchestration-live-2026-11-30/README.md)

### 過去の拡張構成での動作確認

Windows上のエンジンに専用Unixソケットから接続する隔離Compose環境で、HTTPSとSecure Cookie、模擬AIの施設案内、許諾済み施設VRMのEdgeでの描画を確認しました。実際のVOICEVOX 0.25.2で合成した2.56秒の日本語音声を、Linuxコンテナのfaster-whisper-small（CPU・int8）で認識できました。この環境での初回処理は19.34秒で、うちモデル読み込みが13.43秒、認識が4.48秒でした。EmbeddingGemmaの768次元ベクトルをPostgreSQLに保存し、Hybrid検索で登録資料を参照できました。これらは合成音声と架空データによる確認です。物理マイク・端末のスピーカー・Docker Desktopのホスト名経路は別途確認が必要です。

## 実LLMを使う場合

`compose.live.yaml` を重ねて、専用のComposeプロジェクトとDBボリュームで起動します。運用者のAPIキー、初回専用の空台帳、推奨モデル、Ollamaの準備、生成停止での確認から有効化までのコマンドをまとめています。既存の運用環境では、現在の台帳と承認済みの累計上限を引き継いでください。 [実AIの初回設定](real-ai-setup.md)

既定は `integrated` ルーティング、Character v4、`natural` 案内、`hybrid` 検索で、生成停止です。比較時は `RDP_COMPOSE_KNOWLEDGE_ROUTING=rules|llm|integrated`、`RDP_COMPOSE_GUIDANCE_ANSWER=sealed|natural`、`RDP_COMPOSE_KNOWLEDGE_SEARCH=legacy|hybrid|agentic` を切り替えます。抽出・要約・収集設定は個別設定がなければ `LLM_MODEL` と `LLM_REASONING_EFFORT` を継承します。文章要約の自動作成は、運用者が選ぶ別の設定 `AI_ENRICHMENT_ENABLED=true` です。

`RDP_COMPOSE_LIVE_SETTINGS` と `RDP_COMPOSE_LEDGER_DIR` は非公開の設定・台帳ディレクトリの絶対パスです。同じ設定、台帳ファイル、累計上限をAPIとWorkerで共有します。HybridのDense検索と関連話題の判定を併用する場合は `RDP_COMPOSE_SEMANTIC_TOPICS=true` にして、`compose.host-services.yaml` を重ね、`--profile embeddings --profile semantic-topics` を両方指定します。プロファイルはAPIとWorkerをそれぞれローカルのEmbeddingGemmaへ接続します。 [最終監査での実動作範囲](evaluation/README.md)
