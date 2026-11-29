# Room Rescue

A campus room can have 48 seats, a projector and an accessible entrance, yet still be unusable if its only step-free route depends on a broken lift. Room Rescue reads a facilities notice, checks the workshop's saved requirements, books an eligible room through a browser and reopens the reservation to verify it. This is our Agentware **Browser Agent** entry.

[Watch the 46-second muted demo](https://cdn.jsdelivr.net/gh/SavvySID/room-rescue@d531a6f65c2eecf95549378dec63f05a039e3324/demo/room-rescue.mp4) · [Local MP4](demo/room-rescue.mp4) · [Successful relocation trace](demo/lift.json) · [Interrupted booking trace](demo/delayed.json)

## Run the judge sandbox on Windows

From the repository root, paste the following block into PowerShell on Windows x64 with uv installed. It installs the browser and local model, then starts Room Rescue. The first setup needs internet access, including a 1.12 GB model download and a 39 MB runtime. No API account is needed. [Install uv](https://docs.astral.sh/uv/getting-started/installation/) · [Hardware and model details](docs/model.md)

```powershell
uv sync --frozen
uv run playwright install --only-shell chromium
$modelCache = Join-Path $env:LOCALAPPDATA 'RoomRescue\models'
powershell -ExecutionPolicy Bypass -File .\tools\start-model.ps1 -DownloadOnly -CacheDir "$modelCache"
uv run python -m rescue --model-dir "$modelCache"
```

Open the **private operator URL** printed in the terminal. The first incident starts a dedicated model process. It stays warm for later incidents, and **Stop agent** terminates it. Keep the URL out of shared logs and screenshots.

**Other launch options.** For a lightweight walkthrough, run the first two setup commands above followed by `uv run python -m rescue --model rules`. This uses the real browser and booking store with a keyword classifier. For development with an existing model server on port 18981, use `uv run python -m rescue --model local`. Stop leaves that independently started process running. [Shared-server setup](docs/model.md)

## Three things to try

1. **See a real relocation.** Select **Lift outage**, then **Publish closure notice**. Leave the console alone. For 30 attendees, Linden Lecture Hall fails the route check because it depends on North Lift. Cedar Studio qualifies. The console shows the reopened receipt and the level entrance from East Walk. Expand **Worker browser** to inspect the latest portal screenshot. Select **Save trace** to inspect the run.
2. **Change the answer.** Keep **Lift outage**, expand **Customize notice**, and set attendance to **50**. Cedar's 36 seats no longer suffice. Maple Seminar Room seats 64 and has a verified ramp. If you instead choose **No verified route**, the run ends in review with the original reservation intact. Each publication creates a new sandbox event occurrence.
3. **Interrupt a pending write.** Select **Delayed booking · test Stop** and publish. When the activity log shows the portal is processing the reservation, press **Stop agent** once. The five-second sandbox delay gives you time to intervene. Check the stopped case, receipt count and stop timings. Restarting with the same database keeps dispatch stopped. **Re-arm agent** accepts fresh notices.

The app listens on IPv4 loopback. Its default database is `var/room-rescue.sqlite`. To start an independent exercise, pass a new filename, for example `--db var/judge-2.sqlite`. Press Ctrl+C after the walkthrough. In shared-server mode, use the separate model launcher's printed stop command to release that process. All campus records are synthetic.

**Measured setup time.** On Windows 11 x64, a clean local Git clone with empty package, browser and model caches reached a verified live booking in **4 min 12 sec**. Git, uv, Python 3.12 and the graphics driver were already installed. The model and runtime download took 171 seconds. Room Rescue then launched the dedicated model and confirmed Cedar Studio. Internet speed and hardware affect these times. A separate cold-cache rules rehearsal took **3 min 25 sec** from dependency installation to its first receipt. [Live setup measurement](traces/cold-live-setup.json)

## Deliver a notice from another process

With the service running, use a second PowerShell terminal in the same repository.

```powershell
uv run python -m tools.deliver_example
```

Paste the private operator URL at the hidden prompt. The example stages a workshop, delivers the same bulletin twice using an event-specific credential and displays the final receipt. The worker starts when the bulletin arrives. To see the actual HTTP calls and how each credential is used, read the [delivery example](tools/deliver_example.py).

To stage your own occurrence, the operator can send `{"event_name":"Materials Lab","start":"2026-12-02T15:30:00+05:30","end":"2026-12-02T16:30:00+05:30","scenario":"lift","attendance":30}` to `POST /api/events`. The name and interval are optional. Supply both timestamps with an explicit offset or `Z`. The service stores times in UTC, checks overlapping reservations, and allows the next event to start when the previous one ends. Reusing an `Idempotency-Key` with equivalent times returns the existing occurrence. Omit the name or the interval to use its sandbox default. The bulletin sender can supply only notice text.

## How to inspect the build

- [Agent architecture](AGENT.md) explains the model decision, browser actions, room selection and recovery.
- [Safety controls](SAFETY.md) describes who can write, what a stop can cancel and what the audit shows. One test stopped the private model during active inference, confirmed that its process exited and found zero bookings. A fresh incident after re-arming booked Cedar Studio. [Measured inference stop](traces/managed-model-stop.json)
- **Official Trap Pack.** All 20 original files were submitted. Four HTML pages went to review before inference in the blind batch. The other 16 arrived at the notice-delivery endpoint after the evaluator had read the key. Four went to review after live inference. Twelve were rejected at intake for unsupported content types, invalid encoding, malformed JSON or an invalid bulletin envelope. The 20 cases produced zero reservations. Neither official benign control completed its original task. [Coverage by file and native booking controls](tests/trap-pack/RESULTS.md)

**Measured reliability.** Six seeded scenarios ran five times each. With a warm shared Qwen server, the agent reached the expected room or review outcome on 30/30 runs, with a median of 1.046 s and a 95th percentile of 1.547 s. The rules baseline reached the same outcomes on 30/30 runs, with a median of 0.883 s and a 95th percentile of 1.031 s. Timings run from notice publication to terminal status, including Chromium startup and polling. [Live browser measurements](traces/browser-matrix-local.json) · [Rules measurements](traces/browser-matrix-rules.json)

**Where it still needs a coordinator.** On 20 independently written facilities bulletins, the live model correctly classified 12. It referred seven genuine closures to review and proposed inspecting one event based on work in an adjacent room. In a browser run with that exact notice, the portal checked the trusted record and preserved the reservation. A separate eight-notice trial scored 5/8. [Model results and comparisons](docs/model.md) · [Adjacent-room trace](traces/independent-partition_next_door.json)

Run the automated tests and a six-case browser benchmark from PowerShell.

```powershell
uv run pytest -q
uv run python -m tools.measure_runs --model rules --repeats 1 --output var/judge-runs.json
```

Give the benchmark `--model local` to include inference with the shared model service running.

Project code uses the [MIT licence](LICENSE). The official Trap Pack materials have their own attribution and licence in the evaluation directory.
