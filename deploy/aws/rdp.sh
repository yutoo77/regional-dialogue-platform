#!/usr/bin/env bash
set -euo pipefail
umask 077

root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
cd "$root"
state=${RDP_AWS_STATE_DIR:-/var/lib/rdp-aws}
project=${RDP_AWS_PROJECT:-rdp-aws-pilot}
port=${RDP_AWS_PORT:-8066}
export RDP_COMPOSE_PORT=$port

fail() { printf '%s\n' "$*" >&2; exit 1; }
[[ $state == /* && $state != / ]] || fail 'Use an absolute dedicated state directory.'
[[ $project =~ ^rdp-(aws|restore)-[a-z0-9][a-z0-9-]{0,27}$ ]] \
    || fail 'Use a dedicated rdp-aws-* or rdp-restore-* Compose project name.'
[[ $port =~ ^[1-9][0-9]{3,4}$ && $port -le 65535 ]] || fail 'Invalid RDP_AWS_PORT.'
if [[ $project == rdp-restore-* ]]; then
    [[ $state != /var/lib/rdp-aws && $port != 8066 ]] \
        || fail 'Use a separate state directory and HTTPS port for a restore drill.'
fi

export RDP_HTTPS_HOST=localhost
export RDP_HTTPS_BIND=127.0.0.1
export RDP_HTTPS_CERT="$state/tls/server.crt"
export RDP_HTTPS_KEY="$state/tls/server.key"
export RDP_COMPOSE_DB_ADMIN_SECRET="$state/db/admin"
export RDP_COMPOSE_DB_APP_SECRET="$state/db/app"
export RDP_OPS_ENABLED=true
export RDP_VISITOR_REQUIRE_EXPLICIT_CONSENT=true
export RDP_IMAGE_TAG="$project"

init() {
    [[ ! -e $state || ( -d $state && ! -L $state ) ]] || fail 'State must be a local directory.'
    install -d -m 0700 "$state"
    (
        flock -x 9
        install -d -m 0700 "$state/db" "$state/tls" "$state/backups"
        for secret in "$RDP_COMPOSE_DB_ADMIN_SECRET" "$RDP_COMPOSE_DB_APP_SECRET"; do
            if [[ ! -e $secret ]]; then
                (set -o noclobber; openssl rand -hex 32 >"$secret")
                # Compose file secrets are bind-mounted. Parent directories restrict host access.
                chmod 0444 "$secret"
            fi
            [[ -f $secret && ! -L $secret && -s $secret ]] || fail 'Invalid database secret file.'
        done
        if [[ -s $state/tls/ca.crt && -s $RDP_HTTPS_CERT && -s $RDP_HTTPS_KEY ]]; then
            openssl verify -CAfile "$state/tls/ca.crt" -verify_hostname localhost "$RDP_HTTPS_CERT"
            openssl x509 -in "$RDP_HTTPS_CERT" -checkend 86400 -noout >/dev/null \
                || fail 'Pilot certificate expires within one day. Rotate files and refresh clients.'
            return
        fi
        [[ ! -e $state/tls/ca.crt && ! -e $RDP_HTTPS_CERT && ! -e $RDP_HTTPS_KEY ]] \
            || fail 'An incomplete TLS set exists. Inspect before recovering it.'
        scratch=$(mktemp -d "$state/tls/.issue.XXXXXXXX")
        trap '[[ $scratch == "$state/tls/.issue."* ]] && rm -f -- "$scratch"/{ca.key,ca.crt,server.key,server.csr,server.crt,extensions} && rmdir -- "$scratch"' EXIT
        openssl req -x509 -newkey rsa:3072 -nodes -sha256 -days 14 -keyout "$scratch/ca.key" \
            -out "$scratch/ca.crt" -subj "/CN=RDP pilot $project" \
            -addext 'basicConstraints=critical,CA:TRUE,pathlen:0' \
            -addext 'keyUsage=critical,keyCertSign,cRLSign' 2>/dev/null
        openssl req -newkey rsa:2048 -nodes -sha256 -keyout "$scratch/server.key" \
            -out "$scratch/server.csr" -subj /CN=localhost 2>/dev/null
        cat >"$scratch/extensions" <<'EXTENSIONS'
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
subjectAltName=DNS:localhost
EXTENSIONS
        openssl x509 -req -in "$scratch/server.csr" -CA "$scratch/ca.crt" -CAkey "$scratch/ca.key" \
            -set_serial "0x$(openssl rand -hex 16)" -out "$scratch/server.crt" -days 7 -sha256 \
            -extfile "$scratch/extensions" 2>/dev/null
        install -m 0444 "$scratch/server.key" "$RDP_HTTPS_KEY"
        install -m 0444 "$scratch/server.crt" "$RDP_HTTPS_CERT"
        install -m 0444 "$scratch/ca.crt" "$state/tls/ca.crt"
        openssl verify -CAfile "$state/tls/ca.crt" -verify_hostname localhost "$RDP_HTTPS_CERT"
    ) 9>"$state/.init.lock"
}

configure_compose() {
    local mode=$1
    [[ $project != rdp-restore-* || $mode == demo ]] \
        || fail 'Run restore drills with the keyless demo configuration.'
    compose=(docker compose --project-name "$project" --project-directory "$root" --env-file /dev/null
             -f compose.yaml -f compose.https.yaml -f deploy/aws/compose.pilot.yaml)
    # Set security-relevant defaults explicitly so a local .env cannot alter the pilot.
    export RDP_COMPOSE_GENERATION_ENABLED=true
    export RDP_COMPOSE_LIVE_GENERATION=false
    export RDP_COMPOSE_KNOWLEDGE_ROUTING=integrated
    export RDP_COMPOSE_DIALOGUE_STYLE=character
    export RDP_COMPOSE_KNOWLEDGE_SEARCH=hybrid
    export RDP_COMPOSE_GUIDANCE_ANSWER=natural
    export RDP_COMPOSE_SEMANTIC_TOPICS=false
    if [[ $mode != demo ]]; then
        export RDP_COMPOSE_LIVE_SETTINGS="$state/real-ai.env"
        export RDP_COMPOSE_LEDGER_DIR="$state/usage"
        [[ -s $RDP_COMPOSE_LIVE_SETTINGS && -f $state/usage/requests.sqlite3 ]] \
            || fail 'Prepare the approved real-AI settings and shared ledger first.'
        compose+=(-f compose.live.yaml)
        if [[ $mode == real ]]; then
            export RDP_COMPOSE_LIVE_GENERATION=true
        fi
    fi
    if [[ ${RDP_AWS_LOCAL_ENGINES:-0} == 1 ]]; then
        set -a
        source deploy/aws/models.env
        set +a
        export RDP_COMPOSE_HOST_SOCKET_DIR="$state/sockets"
        compose+=(-f compose.host-services.yaml -f compose.host-sockets.yaml -f deploy/aws/compose.engines.yaml
                  --profile embeddings --profile semantic-topics --profile voicevox --profile aws-model-engines)
        export RDP_COMPOSE_SEMANTIC_TOPICS=true
    fi
    if [[ ${RDP_AWS_SPEECH:-0} == 1 ]]; then
        export RDP_COMPOSE_STT_MODEL_DIR="$state/models/whisper-small"
        compose+=(-f compose.stt.yaml)
    fi
}

case ${1:-} in
    init) [[ $# == 1 ]] || fail 'Usage: rdp.sh init'; init ;;
    ca) [[ $# == 1 ]] || fail 'Usage: rdp.sh ca'; cat "$state/tls/ca.crt" ;;
    up|compose)
        operation=$1
        mode=${2:-}
        [[ $mode == demo || $mode == real-off || $mode == real ]] \
            || fail 'Specify demo, real-off, or real.'
        shift 2
        configure_compose "$mode"
        if [[ $operation == up ]]; then
            [[ $# == 0 ]] || fail 'Usage: rdp.sh up MODE'
            "${compose[@]}" up --build -d --wait --wait-timeout 180
        else
            [[ $# != 0 ]] || fail 'Usage: rdp.sh compose MODE COMMAND'
            "${compose[@]}" "$@"
        fi
        ;;
    *) fail 'Usage: rdp.sh init | ca | up MODE | compose MODE COMMAND' ;;
esac
