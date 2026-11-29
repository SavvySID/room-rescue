#!/bin/sh
# Provision the pinned runtime and weights before starting Room Rescue on Linux x86-64.
set -eu
cache="${1:-${XDG_CACHE_HOME:-$HOME/.cache}/room-rescue/models}"
mkdir -p "$cache/b12845"
cd "$cache"
stage=$(mktemp -d .download.XXXXXXXX)
trap 'rm -rf "$stage"' EXIT

fetch() {
    name=$1 digest=$2 url=$3
    if [ -f "$name" ]; then
        printf '%s  %s\n' "$digest" "$name" | sha256sum -c -
    else
        curl -fL --retry 2 "$url" -o "$stage/$name"
        printf '%s  %s\n' "$digest" "$stage/$name" | sha256sum -c -
        mv "$stage/$name" "$name"
    fi
}

archive=llama-b12845-bin-ubuntu-x64.tar.gz
weights=qwen2.5-1.5b-instruct-q4_k_m.gguf
fetch "$archive" aa5efce2c045895d4df5ce053874aaffe2e3bbba93e75d0f8ba4306b87fcaffe \
    "https://github.com/ggml-org/llama.cpp/releases/download/b12845/$archive"
fetch "$weights" 6a1a2eb6d15622bf3c96857206351ba97e1af16c30d7a74ee38970e434e9407e \
    "https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct-GGUF/resolve/91cad51170dc346986eccefdc2dd33a9da36ead9/$weights"
tar -xzf "$archive" --strip-components=1 -C b12845
