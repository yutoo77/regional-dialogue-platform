# 実AIの初回設定

引き渡し後に、運用者のOpenAIプロジェクトと専用の利用台帳でRDPを起動する手順です。初回は生成を止めた状態で接続と構成を確認します。日常運用へ切り替える前に、施設で外部送信の対象、保存方針、モデルの利用権限、利用回数と予算を決めてください。 [単一施設の運用手順](single-facility-operations.md)

## 1. 実AI専用のファイルを準備する

以下の例は、LinuxまたはWSLのBashで、展開したRDPのルートから実行します。Docker Engine 28以降、Docker Compose 2.24.4以降、Python 3、OpenSSLと、ファイルの所有権を設定できる権限を用意します。秘密と台帳はローカルの非公開領域に置きます。WSLでは、SQLiteのファイルロックとLinuxの所有権を使えるよう、WSL側のLinuxファイルシステムに展開してください。Docker Desktopを利用する場合は、そのディレクトリを実行するDocker環境から読み書きできるか確認します。

次のコマンドは、利用履歴のない**新規の施設・運用環境の初回だけ**実行します。既存の台帳がある運用環境は、台帳・承認済みの累計上限を同じまま使用してください。既存のディレクトリや台帳がある場合、コマンドは作成を中断します。

```bash
(
  set -euo pipefail
  set +x
  umask 077
  mkdir -p .local
  rdp_live_dir="$(pwd -P)/.local/rdp-live"
  mkdir "$rdp_live_dir"
  mkdir "$rdp_live_dir/usage"

  python3 - "$rdp_live_dir/usage/requests.sqlite3" <<'PY'
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import sys

path = Path(sys.argv[1]).resolve()
fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
os.close(fd)
with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as db, db:
    db.execute("""
        CREATE TABLE requests (
            call_id TEXT PRIMARY KEY,
            task TEXT,
            model TEXT,
            reserved_usd REAL,
            input_bound INTEGER,
            output_bound INTEGER,
            created_at TEXT
        )
    """)
    print("利用台帳を作成しました。予約回数", db.execute("SELECT COUNT(*) FROM requests").fetchone()[0])
PY

  for rdp_secret in db-admin-password db-app-password; do
    openssl rand -hex 32 > "$rdp_live_dir/$rdp_secret"
    chmod 0444 "$rdp_live_dir/$rdp_secret"
  done
  sudo chown 10001:10001 "$rdp_live_dir/usage" "$rdp_live_dir/usage/requests.sqlite3"
)
```

初期化は名前・工程・予約額などを記録する空のSQLite台帳を作ります。実行結果を管理するテーブルは最初の予約時にRDPが作ります。APIとWorkerは同じ台帳を読み書きするため、UID 10001で台帳ファイルと親ディレクトリに書き込める必要があります。親の `.local/rdp-live/` には通常ユーザーからのアクセスを制限し、台帳のディレクトリだけをコンテナにマウントします。

## 2. 運用者のキーと上限を設定する

施設の運用に使用するOpenAIプロジェクトから、利用権限のあるAPIキーを用意します。下の入力では文字を画面に表示しません。新規構成の回数・予算の数値は例です。実際に承認された累計上限に書き換えてから生成を有効にしてください。RDPの予約額は請求額やプロバイダ側の利用枠とは別です。

```bash
(
  set -euo pipefail
  set +x
  set -o noclobber
  umask 077
  rdp_live_dir="$(pwd -P)/.local/rdp-live"
  if [[ -e "$rdp_live_dir/live.env" || -L "$rdp_live_dir/live.env" ]]; then
    printf '%s\n' '設定ファイルはすでにあります。既存の設定を確認してください。' >&2
    exit 1
  fi
  read -rs -p '運用者のOpenAI APIキーを入力してください ' rdp_openai_key
  printf '\n'
  if [[ ! $rdp_openai_key =~ ^sk-[A-Za-z0-9_-]+$ ]]; then
    printf '%s\n' 'キーの形式を確認してください。設定は保存していません。' >&2
    exit 1
  fi
  {
    cat <<'ENV'
LLM_PROVIDER=openai_compatible
LLM_BASE_URL=https://api.openai.com/v1
LLM_RESPONSE_FORMAT=json_schema
LLM_MODEL=gpt-6.2-sol
LLM_REASONING_EFFORT=low
LLM_DIALOGUE_MODEL=gpt-6.2-sol
LLM_DIALOGUE_REASONING_EFFORT=low
LLM_GUIDANCE_MODEL=gpt-6.2-sol
LLM_GUIDANCE_REASONING_EFFORT=medium
LLM_KNOWLEDGE_ASSESS_MODEL=gpt-6-luna
LLM_KNOWLEDGE_ASSESS_REASONING_EFFORT=low
LLM_SEMANTIC_GROUP_MODEL=gpt-6.2-sol
LLM_SEMANTIC_GROUP_REASONING_EFFORT=medium
LLM_REQUEST_LIMIT=12
LLM_BUDGET_USD=1
LLM_USAGE_PATH=/var/lib/rdp/usage/requests.sqlite3
AI_ENRICHMENT_ENABLED=false
ENV
    printf 'LLM_API_KEY=%s\n' "$rdp_openai_key"
  } > "$rdp_live_dir/live.env"
  unset rdp_openai_key
)
```

設定ファイル、DBの秘密、台帳を配布物やバージョン管理に含めず、運用者が管理します。Docker管理権限のある利用者はコンテナの環境変数を確認できるため、権限を限定してください。設定を診断するときは、キーが含まれる環境変数の一覧や、Composeの展開済み設定を共有せず、次節の確認を使います。 [工程別設定と利用上限](../.env.example)

## 3. Ollamaを準備して生成停止で起動する

Hybrid RAGと関連話題の処理は、事前に用意したローカルのOllamaと `embeddinggemma:latest` を使います。Ollamaを動かす端末で `ollama list` を実行し、モデルがなければ `ollama pull embeddinggemma:latest` で取得します。Composeプロキシの標準接続先はDocker Desktopから届く `http://host.docker.internal:11434` です。その接続先が使えないネイティブWSLでは、承認済みのホスト側Unixソケット中継を準備します。中継を使う場合は `RDP_COMPOSE_HOST_SOCKET_DIR` に専用ディレクトリの絶対パスを指定し、以下のComposeコマンドで `-f compose.host-sockets.yaml` を `compose.host-services.yaml` の後に追加します。 [ホストサービスの接続と音声](docker-compose.md)

以下の配列を設定した同じBashで、以降のコマンドを続けて実行します。例ではポート8166を使います。

```bash
rdp_live_dir="$(pwd -P)/.local/rdp-live"
export RDP_COMPOSE_LIVE_SETTINGS="$rdp_live_dir/live.env"
export RDP_COMPOSE_LEDGER_DIR="$rdp_live_dir/usage"
export RDP_COMPOSE_DB_ADMIN_SECRET="$rdp_live_dir/db-admin-password"
export RDP_COMPOSE_DB_APP_SECRET="$rdp_live_dir/db-app-password"
export RDP_COMPOSE_PORT=8166
export RDP_COMPOSE_LIVE_GENERATION=false
export RDP_COMPOSE_KNOWLEDGE_ROUTING=integrated
export RDP_COMPOSE_DIALOGUE_STYLE=character
export RDP_COMPOSE_KNOWLEDGE_SEARCH=hybrid
export RDP_COMPOSE_GUIDANCE_ANSWER=natural
export RDP_COMPOSE_EMBEDDING_MODEL=embeddinggemma:latest
export RDP_COMPOSE_SEMANTIC_TOPICS=true
export RDP_COMPOSE_SEMANTIC_TOPIC_JUDGE=llm
rdp_live=(docker compose -p rdp-handoff-live
  -f compose.yaml -f compose.live.yaml -f compose.host-services.yaml
  --profile embeddings --profile semantic-topics)

"${rdp_live[@]}" config --quiet
"${rdp_live[@]}" up --build -d --wait
"${rdp_live[@]}" ps
curl --fail --silent --show-error http://127.0.0.1:8166/api/health
```

初期状態は `status=ok`、`ai_mode=llm`、`generation_enabled=false`、`knowledge_search=hybrid` です。生成停止中はWorkerコンテナが健全でも、ヘルス応答の `job_worker_mode` は `disabled` になります。検索と関連話題の両方を使う場合、`embeddings-proxy` と `worker-embeddings-proxy` がともに健全であることを確認します。

次の確認はAPI呼び出しを発生させません。両サービスから同じパスの台帳を開いてSQLiteの書き込みロックを確認し、予約回数と累計予約額だけを表示します。設定例の初回はどちらも0です。ロックが取れない場合やプロキシが健全でない場合は、生成停止のまま保存先や接続を確認してください。

```bash
for rdp_service in api worker; do
  "${rdp_live[@]}" exec -T "$rdp_service" python - <<'PY'
from contextlib import closing
import math
import os
from pathlib import Path
import sqlite3

path = Path(os.environ["LLM_USAGE_PATH"]).resolve()
if (not path.is_relative_to("/var/lib/rdp/usage") or not path.is_file()
        or not os.access(path, os.W_OK) or not os.access(path.parent, os.W_OK)
        or os.environ.get("LLM_REQUIRE_EXISTING_LEDGER") != "true"):
    raise SystemExit("共有利用台帳の保存先・権限・必須設定を確認してください。")
budget = float(os.environ["LLM_BUDGET_USD"])
if (not os.environ.get("LLM_API_KEY") or int(os.environ["LLM_REQUEST_LIMIT"]) <= 0
        or not math.isfinite(budget) or budget <= 0):
    raise SystemExit("キーと承認済み上限を確認してください。")
with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as db:
    db.execute("BEGIN IMMEDIATE")
    count, total = db.execute("SELECT COUNT(*), COALESCE(SUM(reserved_usd),0) FROM requests").fetchone()
    db.rollback()
    print(f"利用台帳を確認しました。予約 {count} 回、予約額 {total:.6f} 米ドル")
PY
done
```

施設と最初の管理者は、別プロジェクトへ登録します。パスワードは対話入力です。

```bash
"${rdp_live[@]}" exec api python /app/docker/run.py python -m backend.app.staff_admin bootstrap \
  --facility-id test-hall --facility-name '架空の展示館' \
  --username hall-admin --display-name '展示館 管理者'
```

## 4. 承認したときだけ生成を開始する

上限・対象データを確認し、運用開始を決めたら、同じプロジェクト、台帳、設定ファイルを使ってAPIとWorkerに反映します。

```bash
export RDP_COMPOSE_LIVE_GENERATION=true
"${rdp_live[@]}" up -d --wait
curl --fail --silent --show-error http://127.0.0.1:8166/api/health
```

生成の開始後は `generation_enabled=true`、`job_worker_mode=external` を確認します。最初は同じPCの [職員・管理者画面](http://127.0.0.1:8166/admin/results) で架空の調査を準備し、発行した来訪者リンクから短い試験をします。調査設定の生成、会話、終了後の抽出、必要に応じた関連付けは台帳に記録されます。生成停止中の接続確認だけでは、OpenAI側のキー・モデルの利用権限は確認できません。

停止するときは `RDP_COMPOSE_LIVE_GENERATION=false` にして同じ引数で `up -d --wait` を実行します。設定変更や再起動後も同じ台帳と専用DBボリュームを使用します。正式な施設接続、HTTPS、バックアップ、復元の手順は運用文書を参照してください。 [Composeでの運用](docker-compose.md) · [単一施設の運用手順](single-facility-operations.md)
