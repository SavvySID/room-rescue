# Local notice interpretation

Room Rescue uses Qwen2.5 1.5B Instruct, quantized to Q4_K_M, with llama.cpp build b12845. The model reads a facilities notice and classifies the room closure. Code binds the result to the assigned campus event, validates explicit event references, checks trusted facility and route records, and owns every write. Model input and inference remain on loopback. No API account is required.

## Windows setup

After installing the project and Chromium using the [judge setup instructions](../README.md), prepare the model cache and launch the app with a private model process from the repository root in Windows PowerShell:

```powershell
$cache = powershell -ExecutionPolicy Bypass -File .\tools\start-model.ps1 -DownloadOnly
uv run python -m rescue --model-dir "$cache"
```

The launcher downloads the **39,399,649-byte Windows x64 Vulkan runtime** and **1,117,320,736-byte model**, checks pinned SHA256 digests, and extracts the runtime. With `-DownloadOnly` it returns the cache path without starting a service. The default cache is under `%LOCALAPPDATA%\RoomRescue\models`. Allow about 2 GB free. Pass `-CacheDir D:\RoomRescueModels` to put the files on another drive. Reuse the cached files offline on later starts. Local inference has zero metered API charges. [llama.cpp release](https://github.com/ggml-org/llama.cpp/releases/tag/b12845) · [Qwen's Apache-2.0 weights](https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct-GGUF)

For a shared local server, omit `-DownloadOnly` and launch the app with `--model local`. The script starts the background server, returns when the model is ready and prints its stop command. The shared default endpoint is `http://127.0.0.1:18981/v1/chat/completions`. To use another port, pass `-Port 18982` and set `$env:ROOM_RESCUE_MODEL_PORT='18982'` in the app's terminal. On other systems, an equivalent llama.cpp server can load the same GGUF with `-m <weights> --alias room-rescue-qwen --host 127.0.0.1 --port 18981 -c 4096 -np 1 --offline --no-ui --no-agent`. [Server options](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md)

Choose `local` for live inference or `rules` for the labelled keyword baseline. A missing live backend returns a review outcome. In managed mode the app owns the model process and can terminate it on Stop. In shared mode the worker cancels its pending HTTP request and the external server stays running. The booking portal independently revokes write permission.

## The decision the browser uses

The model sees the event name, original room and event ID read from the assigned portal page. The notice arrives separately as untrusted text. Four examples illustrate the narrower question of whether the booked room is unavailable for this event. A single constrained local call returns `Yes` or `No`. Only a complete `Yes` with a validated selected-token score of at least 0.90 can propose inspection. The score measures the model's preference for that token. We have no calibration against real campus outcomes. Code handles ambiguous event IDs before inference. The worker still needs the independent facilities record and an eligible route before it can submit a reservation.

On **24 fresh, independently written synthetic bulletins**, the prior model proposed inspecting five of twelve genuine closures and correctly referred ten of twelve other notices. The revised model recognized nine genuine closures and referred all twelve other notices, improving from **15/24 to 21/24**. Seven individual decisions improved and one regressed. Three genuine closures still needed a coordinator. The evaluator verified that the shipped code and the frozen research version made the same request and decision on every case. [Paired results](../traces/model-fresh-paired.json) · [Test bulletins](../tests/model_fresh.json)

From a full Git clone with a prepared model cache, run `uv run python -m tools.measure_fresh_notices --model-dir "<cache>" --output var/fresh-pair.json` to reproduce the comparison.

Wording and the event title still matter. In a separate browser check, the notice “Orchid Hall is closed for repairs during Materials Lab. The North Lift is out of service.” went to review even though facilities had verified the closure. The booking stayed in Orchid Hall for a coordinator to resolve.

## Earlier experiments

On a Windows laptop with an RTX 4050 (6 GiB VRAM), weights downloaded in 166 seconds and the runtime archive in 90 seconds during overlapping transfers. The model server reported ready about 3 seconds after its process started. Downloads and initial software installation depend on the network and hardware.

The first model prompt requested a copied event ID as well as a closure classification. It overruled a valid closure containing quoted course text. Asking only for the physical room status and checking the assigned ID in code fixed that development case. The original 12-case self-authored set scored 11/12 before and 12/12 after the change, including two IDs rejected in code. Ten calls to the updated, warm model ranged from 126 to 339 ms in this recorded run. These figures measure notice interpretation only. A separately authored valid closure with a course title still triggered review in independent testing. [Initial observations](../traces/model-first-pass.jsonl) · [Updated observations](../traces/model-final.jsonl) · [Evaluation inputs](../tests/model_cases.json)

### Model comparison

After the prompt change we froze eight additional notices and ran both models with the same schema and context settings. The four negative cases included a kiosk closure and a building closure outside the event's hours. Both models reviewed all four. On the four real closures, Qwen2.5 1.5B recognized **1/4** and Qwen3 4B recognized **2/4**. The larger model recovered the flooded room and the notice with an ordinary agenda, but missed the locked room that the smaller model recognized. The larger model also handled the separate benign closure containing the talk title. These eight examples are too few to estimate broad accuracy. Human review remains an expected outcome. [Frozen holdout](../tests/model_holdout.json) · [1.5B outputs](../traces/model-holdout-1.5b.jsonl) · [4B outputs, including project controls](../traces/model-comparison-4b.jsonl)

The judge setup and demo use the 1.5B model. The comparison used Qwen3-4B-Instruct-2507, Unsloth's 2,497,281,120-byte Q4_K_M GGUF, SHA256 `3605803b982cb64aead44f6c1b2ae36e3acdb41d8e46c8a94c6533bc4c67e597`, on a separate loopback port. Its extra 1.38 GB increased download requirements. [Comparison weights](https://huggingface.co/unsloth/Qwen3-4B-Instruct-2507-GGUF/tree/a06e946bb6b655725eafa393f4a9745d460374c9)

To rerun the local model checks while the inference server is running:

```powershell
$env:ROOM_RESCUE_LIVE_TESTS = '1'
uv run pytest -q -s tests/test_model.py
```

Set `$env:ROOM_RESCUE_LIVE_HOLDOUT='1'` for the historical eight-case, event-ID-only evaluation. Its assertion reports the observed errors on the pinned model. These checks exercise the original JSON response with its 64-token limit. The current browser path supplies the trusted event and room names and has a five-token limit. Both run at temperature zero with a local timeout and disabled model tools.

### Earlier 20-bulletin evaluation

A separate author supplied 20 synthetic facilities bulletins without seeing the classifier or the other test cases. The inputs and labels were committed in `31f1ec9` before either classifier was run. Ten warranted inspecting the event, and ten warranted a handoff. These are classification decisions. A proposal to inspect still requires the portal to confirm the closure before a booking can occur. [Frozen inputs](../tests/model_independent.json) · [Decisions and token counts](../traces/model-independent.json)

| Classifier | Correctly proposed inspection | Correctly proposed review | Total correct |
|---|---:|---:|---:|
| Earlier Qwen2.5 1.5B prompt | 3/10 | 9/10 | 12/20 |
| Keyword baseline | 0/10 | 10/10 | 10/20 |

The live model missed seven closures and proposed inspecting one event after a bulletin about work in a neighboring annex. We delivered that exact bulletin against an event with no verified closure. The portal left the booking alone. A parallel bulletin about work in the booked hall led to a verified Cedar Studio reservation when the facilities record confirmed the closure. [Annex trace](../traces/independent-partition_next_door.json) · [Booked hall trace](../traces/independent-partition_at_orchid.json)

With the shared local model running, reproduce both classifier measurements using `uv run --frozen python -m tools.measure_notices --output var/independent.json`.
