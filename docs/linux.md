# Run local AI on Ubuntu

For the rules-only walkthrough, use the [judge quickstart](../README.md#judge-quickstart). If your Ubuntu installation lacks Chromium's shared libraries, run `uv sync --frozen`, then `uv run --frozen playwright install-deps chromium` with permission to install system packages. Download and install these prerequisites before disconnecting.

Room Rescue can run its private inference process on an x86-64 or Arm64 Linux CPU. The setup script selects the pinned runtime for the host architecture. Both use the same 1.12 GB model. You need Git, uv, curl, tar, sha256sum and the system libraries for Chromium Headless Shell. [Install uv](https://docs.astral.sh/uv/getting-started/installation/) · [Playwright Linux prerequisites](https://playwright.dev/python/docs/browsers#install-system-dependencies)

From the repository root, paste this block into Bash. It checks both download digests before extracting or starting the model. Keep the cache on a Linux filesystem so the archive's shared-library symlinks work.

```bash
(
  set -eu
  uv sync --frozen --python 3.12
  uv run playwright install --only-shell chromium
  cache="${XDG_CACHE_HOME:-$HOME/.cache}/room-rescue/models"
  sh tools/prepare-model-linux.sh "$cache"
  uv run python -m rescue --model-dir "$cache"
)
```

Open the private operator URL printed in the terminal and select **Publish closure notice**. When the Cedar Studio receipt appears, choose **Stop agent**. To test interruption while a model request is physically in flight, press Ctrl+C to close the operator process and run this from the same checkout.

```bash
uv run python -m tools.check_managed_stop --cache-dir "${XDG_CACHE_HOME:-$HOME/.cache}/room-rescue/models"
```

**Verified on Ubuntu 26.04.1 x86-64 under WSL2.** On an i5-13450HX with 7.6 GiB available to Linux, the test observed the active inference slot, issued Stop, and read the server's SIGKILL exit status before the HTTP response returned. This run took 285 ms from request to response and left zero bookings. After re-arming, a fresh model process and Chromium worker completed the booking and reopened the Cedar Studio receipt. Anonymous inference returned HTTP 401 in the separate lifecycle test. The verification reused a checksum-verified GGUF. A cold Linux setup time has yet to be measured. [Linux stop and recovery trace](../traces/linux-managed-stop.json)

This minimal WSL image needed three Chromium runtime packages (`libasound2t64`, `libnspr4`, `libnss3`). The verification used Ubuntu's signed package index and extracted the libraries into a private directory. A host with the usual Playwright shared libraries can use the setup block as written.
