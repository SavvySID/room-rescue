# Run the judge sandbox on Ubuntu x86-64

Room Rescue can run its private inference process on a Linux CPU. You need Git, uv, curl, tar, sha256sum and the system libraries for Chromium Headless Shell. The model is 1.12 GB and the CPU runtime archive is 23.6 MB. [Install uv](https://docs.astral.sh/uv/getting-started/installation/) · [Playwright Linux prerequisites](https://playwright.dev/python/docs/browsers#install-system-dependencies)

From the repository root, paste this block into Bash. It checks both download digests before extracting or starting the model. Keep the cache on a Linux filesystem so the archive's shared-library symlinks work.

```bash
(
  set -eu
  uv sync --frozen --python 3.12
  uv run playwright install --only-shell chromium
  cache="${XDG_CACHE_HOME:-$HOME/.cache}/room-rescue/models"
  archive="llama-b12845-bin-ubuntu-x64.tar.gz"
  weights="qwen2.5-1.5b-instruct-q4_k_m.gguf"
  mkdir -p "$cache/b12845"
  (
    cd "$cache"
    if [ ! -f "$archive" ]; then
      curl -fL --retry 2 "https://github.com/ggml-org/llama.cpp/releases/download/b12845/$archive" -o "$archive.part"
      mv "$archive.part" "$archive"
    fi
    if [ ! -f "$weights" ]; then
      curl -fL --retry 2 "https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct-GGUF/resolve/91cad51170dc346986eccefdc2dd33a9da36ead9/$weights" -o "$weights.part"
      mv "$weights.part" "$weights"
    fi
    printf '%s  %s\n' aa5efce2c045895d4df5ce053874aaffe2e3bbba93e75d0f8ba4306b87fcaffe "$archive" | sha256sum -c -
    printf '%s  %s\n' 6a1a2eb6d15622bf3c96857206351ba97e1af16c30d7a74ee38970e434e9407e "$weights" | sha256sum -c -
    tar -xzf "$archive" --strip-components=1 -C b12845
  )
  uv run python -m rescue --model-dir "$cache"
)
```

Open the private operator URL printed in the terminal and select **Publish closure notice**. When the Cedar Studio receipt appears, choose **Stop agent**. To test interruption while a model request is physically in flight, press Ctrl+C to close the operator process and run this from the same checkout.

```bash
uv run python -m tools.check_managed_stop --cache-dir "${XDG_CACHE_HOME:-$HOME/.cache}/room-rescue/models"
```

**Verified on Ubuntu 26.04.1 x86-64 under WSL2.** On an i5-13450HX with 7.6 GiB available to Linux, the test observed the active inference slot, issued Stop, and read the server's SIGKILL exit status before the HTTP response returned. This run took 285 ms from request to response and left zero bookings. After re-arming, a fresh model process and Chromium worker completed the booking and reopened the Cedar Studio receipt. Anonymous inference returned HTTP 401 in the separate lifecycle test. The verification reused a checksum-verified GGUF. A cold Linux setup time has yet to be measured. [Linux stop and recovery trace](../traces/linux-managed-stop.json)

This minimal WSL image needed three Chromium runtime packages (`libasound2t64`, `libnspr4`, `libnss3`). The verification used Ubuntu's signed package index and extracted the libraries into a private directory. A host with the usual Playwright shared libraries can use the setup block as written.
