#!/usr/bin/env bash
set +x
set -euo pipefail
set -o noclobber
umask 077

state=/var/lib/rdp-aws
if [[ $EUID != 0 || ! -t 0 || ! -t 1 || ! -d $state || -L $state ]]; then
    printf '%s\n' 'Run this on the initialized RDP pilot host in an interactive root session.' >&2
    exit 1
fi
if [[ -e $state/real-ai.env || -L $state/real-ai.env || -e $state/usage || -L $state/usage ]]; then
    printf '%s\n' 'Existing pilot configuration or usage state. Inspect it instead of initializing it again.' >&2
    exit 1
fi

read -r -s -p 'OpenAI key from the personal RDP pilot project: ' pilot_key
printf '\n'
if [[ ! $pilot_key =~ ^sk-[A-Za-z0-9_-]+$ ]]; then
    printf '%s\n' 'Check the key format. No configuration was written.' >&2
    exit 1
fi

mkdir -m 0700 -- "$state/usage"
python3.12 - "$state/usage/requests.sqlite3" <<'PY'
import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

path = Path(sys.argv[1])
os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
with closing(sqlite3.connect(path)) as db, db:
    db.execute("""CREATE TABLE requests (
        call_id TEXT PRIMARY KEY, task TEXT, model TEXT, reserved_usd REAL,
        input_bound INTEGER, output_bound INTEGER, created_at TEXT
    )""")
PY
chown 10001:10001 "$state/usage" "$state/usage/requests.sqlite3"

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
LLM_REQUEST_LIMIT=30
LLM_BUDGET_USD=2.50
LLM_USAGE_PATH=/var/lib/rdp/usage/requests.sqlite3
AI_ENRICHMENT_ENABLED=false
ENV
    printf 'LLM_API_KEY=%s\n' "$pilot_key"
} >"$state/real-ai.env"
unset pilot_key
printf '%s\n' 'Saved pilot settings and the empty shared ledger. Start with real-off.'
