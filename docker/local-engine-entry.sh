#!/bin/sh
set -eu

invalid_upstream() {
    printf '%s\n' 'ローカルエンジンにはホストの専用ポート、または承認済みのUnixソケットを指定してください。' >&2
    exit 1
}

case "$RDP_ENGINE_NAME" in
    voicevox|ollama) ;;
    *) invalid_upstream ;;
esac

case "$RDP_ENGINE_UPSTREAM" in
    http://host.docker.internal:*)
        port=${RDP_ENGINE_UPSTREAM##*:}
        case "$port" in
            ''|*[!0-9]*) invalid_upstream ;;
        esac
        [ "${#port}" -le 5 ] && [ "$port" -ge 1 ] && [ "$port" -le 65535 ] || invalid_upstream
        ;;
    "unix//run/rdp-host-services/$RDP_ENGINE_NAME.sock")
        [ -S "/run/rdp-host-services/$RDP_ENGINE_NAME.sock" ] || invalid_upstream
        ;;
    *) invalid_upstream ;;
esac

exec "$@"
