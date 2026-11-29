#!/bin/sh
# Provision the pinned native CPU runtime and weights before starting Room Rescue on Linux.
set -eu
machine=$(uname -m)
case "$machine" in
    x86_64|amd64)
        arch=x64
        digest=aa5efce2c045895d4df5ce053874aaffe2e3bbba93e75d0f8ba4306b87fcaffe
        ;;
    aarch64|arm64)
        arch=arm64
        digest=eeebf119c37905fcc0d69cfe39c3aa341a625c3f377650b8ca204e1667d0fa2c
        ;;
    *)
        printf 'Unsupported Linux CPU architecture: %s (supported: x86-64 and arm64).\n' "$machine" >&2
        exit 1
        ;;
esac

cache="${1:-${XDG_CACHE_HOME:-$HOME/.cache}/room-rescue/models}"
if [ -f "$cache/b12845/llama-server" ]; then
    # The two releases ship different CPU plugins. Never mix them in an existing cache.
    elf_machine=$(od -An -tx1 -j18 -N2 "$cache/b12845/llama-server" | tr -d '[:space:]')
    case "$arch/$elf_machine" in
        x64/b700|arm64/3e00)
            printf 'This cache contains a runtime for another CPU. Choose a separate cache directory: %s\n' "$cache" >&2
            exit 1
            ;;
    esac
fi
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

archive=llama-b12845-bin-ubuntu-$arch.tar.gz
weights=qwen2.5-1.5b-instruct-q4_k_m.gguf
fetch "$archive" "$digest" \
    "https://github.com/ggml-org/llama.cpp/releases/download/b12845/$archive"
fetch "$weights" 6a1a2eb6d15622bf3c96857206351ba97e1af16c30d7a74ee38970e434e9407e \
    "https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct-GGUF/resolve/91cad51170dc346986eccefdc2dd33a9da36ead9/$weights"
tar -xzf "$archive" --strip-components=1 -C b12845
