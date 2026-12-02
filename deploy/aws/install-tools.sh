#!/usr/bin/env bash
set -euo pipefail
umask 077

[[ $(uname -m) == x86_64 ]] || { echo 'This pilot uses x86_64.' >&2; exit 1; }
command -v docker >/dev/null
scratch=$(mktemp -d)
trap 'rm -f -- "$scratch/docker-compose-linux-x86_64" "$scratch/buildx-v0.28.0.linux-amd64"; rmdir -- "$scratch"' EXIT

install_plugin() {
    local name=$1 repository=$2 version=$3 asset=$4 digest=$5
    local target="${DOCKER_CONFIG:-$HOME/.docker}/cli-plugins"
    curl --fail --silent --show-error --location --proto '=https' \
        --connect-timeout 15 --max-time 300 \
        "https://github.com/docker/$repository/releases/download/$version/$asset" -o "$scratch/$asset"
    printf '%s  %s\n' "$digest" "$asset" | (cd "$scratch" && sha256sum --check --strict)
    install -d -m 0700 "$target"
    install -m 0755 "$scratch/$asset" "$target/$name"
}

install_plugin docker-compose compose v2.40.3 docker-compose-linux-x86_64 \
    dba9d98e1ba5bfe11d88c99b9bd32fc4a0624a30fafe68eea34d61a3e42fd372
install_plugin docker-buildx buildx v0.28.0 buildx-v0.28.0.linux-amd64 \
    696bc104bac3bb708eff1af3f8bbc09fda0fd88f5757c1f9b404a35117889224
docker compose version
docker buildx version
