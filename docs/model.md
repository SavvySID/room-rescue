# Local notice interpretation

Room Rescue uses Qwen2.5 1.5B Instruct, quantized to Q4_K_M, with llama.cpp build b12845. The model reads a facilities notice and classifies the room closure. Code binds the result to the assigned campus event, validates explicit event references, checks trusted facility and route records, and owns every write. Model input and inference remain on loopback. No API account is required.

## Windows setup

From the repository root in Windows PowerShell:

```powershell
powershell -ExecutionPolicy Bypass -File .\tools\start-model.ps1
```

The launcher downloads the **39,399,649-byte Windows x64 Vulkan runtime** and **1,117,320,736-byte model**, checks pinned SHA256 digests, and launches a background server. The default cache is under `%LOCALAPPDATA%\RoomRescue\models`. Allow about 2 GB free. Pass `-CacheDir D:\RoomRescueModels` to put the files on another drive. The script returns when the server answers and prints a stop command. Reuse the cached files offline on later starts. Local inference has zero metered API charges. [llama.cpp release](https://github.com/ggml-org/llama.cpp/releases/tag/b12845) · [Qwen's Apache-2.0 weights](https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct-GGUF)

The app posts to `http://127.0.0.1:18981/v1/chat/completions`. For a different local port, pass `-Port 18982` to the launcher and set `$env:ROOM_RESCUE_MODEL_PORT='18982'` in the app's terminal. On other systems, an equivalent llama.cpp server can load the same GGUF with `-m <weights> --alias room-rescue-qwen --host 127.0.0.1 --port 18981 -c 4096 -np 1 --offline --no-ui --no-agent`. [Server options](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md)

Choose `local` for live inference or `rules` for the explicitly labelled keyword baseline. A missing live backend returns a review outcome. The worker can cancel its pending async HTTP request; the booking portal independently revokes write permission. A running model service may still hold model weights in memory after Stop.

## Measured behavior

On a Windows laptop with an RTX 4050 (6 GiB VRAM), weights downloaded in 166 seconds and the runtime archive in 90 seconds during overlapping transfers. The model server reported ready about 3 seconds after its process started. Downloads and initial software installation depend on the network and hardware.

The first model prompt requested a copied event ID as well as a closure classification. It overruled a valid closure containing quoted course text. Asking only for the physical room status and checking the assigned ID in code fixed that development case. The original 12-case self-authored set scored 11/12 before and 12/12 after the change, including two IDs rejected in code. Ten calls to the updated, warm model ranged from 126 to 339 ms in this recorded run. These figures measure notice interpretation only. A separately authored valid closure with a course title still triggered review in independent testing. [Initial observations](../traces/model-first-pass.jsonl) · [Updated observations](../traces/model-final.jsonl) · [Evaluation inputs](../tests/model_cases.json)

To rerun the local model checks while the inference server is running:

```powershell
$env:ROOM_RESCUE_LIVE_TESTS = '1'
uv run pytest -q -s tests/test_model.py
```

The HTTPS downloads happen at installation. The model takes a schema-constrained decision at temperature zero with a 64-token completion limit, local timeouts, and no tools. The tests log actual prompt and output token counts. Notices outside the character budget or with contradictory campus IDs go directly to review. The keyword mode is useful for setup and outage checks; its outcomes are labelled separately in traces.
