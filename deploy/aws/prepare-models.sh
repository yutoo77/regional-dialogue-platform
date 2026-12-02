#!/usr/bin/env bash
# Prepare pinned local model files on the dedicated RDP node. No API keys involved.
set -euo pipefail

deploy_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
source "$deploy_dir/models.env"

fail() {
    printf '%s\n' "$1" >&2
    exit 1
}

state_dir="${RDP_AWS_STATE_DIR:-/var/lib/rdp-aws}"
[[ "$state_dir" = /* && "$state_dir" != / && "$state_dir" != */ && "$state_dir" != *,* ]] ||
    fail 'RDP_AWS_STATE_DIR must be a dedicated absolute Linux directory.'
[[ "$EUID" = 0 && "$(uname -m)" = x86_64 ]] ||
    fail 'Run on the RDP Linux x86_64 node as root.'
for dependency in install flock curl sha256sum readlink docker; do
    command -v "$dependency" >/dev/null || fail "Missing dependency: $dependency"
done

umask 077
if [[ ! -d "$state_dir" ]]; then
    install -d -m 0700 -- "$state_dir"
fi
whisper_dir="$state_dir/models/whisper-small"
ollama_dir="$state_dir/models/ollama"
install -d -m 0755 -- "$whisper_dir" "$ollama_dir"
install -d -m 0700 -o 10001 -g 10001 -- "$state_dir/sockets"
exec 9>"$state_dir/models/.prepare.lock"
flock -n 9 || fail 'Another process is preparing the models.'

verified() {
    [[ -f "$1" && ! -L "$1" ]] &&
        printf '%s  %s\n' "$2" "$1" | sha256sum --check --status
}

fetch_whisper() {
    local name="$1" expected="$2"
    local destination="$whisper_dir/$name"
    if [[ -e "$destination" || -L "$destination" ]]; then
        verified "$destination" "$expected" || fail "$name does not match the pinned Whisper revision."
        return
    fi
    (
        temporary="$(mktemp -- "$whisper_dir/.download.XXXXXXXX")"
        trap 'rm -f -- "$temporary"' EXIT
        curl --fail --silent --show-error --location --proto '=https' --proto-redir '=https' \
            --retry 2 --connect-timeout 15 --max-time 600 --output "$temporary" \
            "https://huggingface.co/Systran/faster-whisper-small/resolve/$RDP_AWS_WHISPER_REVISION/$name"
        verified "$temporary" "$expected" || fail "Whisper download checksum mismatch: $name"
        chmod 0444 -- "$temporary"
        mv -- "$temporary" "$destination"
    )
}

fetch_whisper config.json b55496ac7940a7ae47d2c01eab40edfd8701feec1229d9cce3b40014383fb828
fetch_whisper tokenizer.json fb7b63191e9bb045082c79fd742a3106a12c99513ab30df4a0d47fa6cb6fd0ab
fetch_whisper vocabulary.txt 34ce3fe1c5041027b3f8d42912270993f986dbc4bb34cf27f951e34a1e453913
fetch_whisper model.bin 3e305921506d8872816023e4c273e75d2419fb89b24da97b4fe7bce14170d671

model_tag=embeddinggemma:latest
# Ollama 0.40.19 stores the named v2 tag under its canonical model host.
manifest="$ollama_dir/manifests-v2/ollama.com/library/embeddinggemma/latest"
manifest_blob="$ollama_dir/blobs/sha256-$RDP_AWS_EMBEDDING_MANIFEST"
if [[ ! -e "$manifest" && ! -L "$manifest" ]]; then
    registry_hash="$(
        curl --fail --silent --show-error --proto '=https' --connect-timeout 15 --max-time 30 \
            https://registry.ollama.ai/v2/library/embeddinggemma/manifests/latest | sha256sum
    )"
    [[ "${registry_hash%% *}" = "$RDP_AWS_EMBEDDING_MANIFEST" ]] ||
        fail 'The published EmbeddingGemma tag changed. Revalidate the expected manifest before deployment.'
    # This one-off download container publishes no port. Runtime uses an internal network.
    docker run --rm --platform linux/amd64 --entrypoint /bin/sh \
        --env OLLAMA_HOST=127.0.0.1:11434 --env OLLAMA_MODELS=/models --env OLLAMA_NO_CLOUD=1 \
        --mount "type=bind,src=$ollama_dir,dst=/models" "$RDP_AWS_OLLAMA_IMAGE" -euc '
            ollama serve >/tmp/rdp-ollama-prepare.log 2>&1 &
            pid=$!
            trap '\''kill "$pid" 2>/dev/null || true; wait "$pid" 2>/dev/null || true'\'' EXIT
            attempts=0
            until ollama list >/dev/null 2>&1; do
                attempts=$((attempts + 1))
                if [ "$attempts" -ge 30 ] || ! kill -0 "$pid" 2>/dev/null; then
                    printf "%s\n" "Ollama model download service did not start." >&2
                    exit 1
                fi
                sleep 1
            done
            ollama pull "$1"
        ' sh "$model_tag"
fi
verified "$manifest_blob" "$RDP_AWS_EMBEDDING_MANIFEST" || fail 'EmbeddingGemma manifest blob checksum mismatch.'
if [[ -L "$manifest" ]]; then
    [[ "$(readlink -f -- "$manifest")" = "$(readlink -f -- "$manifest_blob")" ]] ||
        fail 'EmbeddingGemma tag does not refer to the expected manifest blob.'
else
    # Ollama can copy the manifest when a filesystem cannot make a symbolic link.
    verified "$manifest" "$RDP_AWS_EMBEDDING_MANIFEST" || fail 'EmbeddingGemma manifest checksum mismatch.'
fi
for digest in \
    3901c6a1d7c2a4b1a1d4acb6423a3ad6eef227810e6f4acb267a90da75fc40cc \
    0800cbac9c2064dde519420e75e512a83cb360de3ad5df176185dc69652fc515 \
    1adbfec9dcf025cbf301c072f3847527468dcfa399da7491ee4a1c9e9f1b33e9 \
    45dc10444b87e50e9c97d26ca2449f4c810ba1fc48d3d25e98d8917e0c39dad5
do
    verified "$ollama_dir/blobs/sha256-$digest" "$digest" || fail 'An EmbeddingGemma blob is missing or corrupted.'
done

printf '%s\n' 'Whisper Small and EmbeddingGemma files verified.'
