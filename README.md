# Room Rescue

A campus room can have 48 seats, a projector and an accessible entrance, yet still be unusable if its only step-free route depends on a broken lift. Room Rescue reads a facilities notice, checks the workshop's saved requirements, books an eligible room through a browser and reopens the reservation to verify it. This is our Agentware **Browser Agent** entry.

[Watch the muted demo](demo/room-rescue.mp4) · [Successful relocation trace](demo/lift.json) · [Interrupted booking trace](demo/delayed.json)

## Run the judge sandbox on Windows

Use PowerShell in the repository root with uv on your path. These commands install the locked Python environment and Playwright's browser. The first installation needs internet access. [Install uv](https://docs.astral.sh/uv/getting-started/installation/)

```powershell
uv sync --frozen
uv run playwright install --only-shell chromium
```

**Live AI, as shown in the video.** On Windows x64 the launcher downloads roughly 1.12 GB of model weights plus a 39 MB runtime. It starts the local Qwen server in the background and waits until it is ready. No API key is needed. [Hardware, download and model details](docs/model.md)

```powershell
powershell -ExecutionPolicy Bypass -File .\tools\start-model.ps1
uv run python -m rescue --model local
```

**Lightweight rules baseline.** To try the browser, booking store and Stop control without downloading model weights, start the app using `uv run python -m rescue --model rules`. The console identifies the mode. Live mode sends a case to review when inference is unavailable. Switching modes requires restarting the app.

In either mode, open the **private operator URL** printed in the terminal. It opens the local console on port 8765. Keep that URL out of shared logs and screenshots.

## Three things to try

1. **See a real relocation.** Select **Lift outage**, then **Publish closure notice**. Leave the console alone. For 30 attendees, Linden Lecture Hall fails the route check because it depends on North Lift. Cedar Studio qualifies. The console shows the reopened receipt and the level entrance from East Walk. Expand **Worker browser** to inspect the latest portal screenshot. Select **Save trace** to inspect the run.
2. **Change the answer.** Keep **Lift outage**, expand **Customize notice**, and set attendance to **50**. Cedar's 36 seats no longer suffice. Maple Seminar Room seats 64 and has a verified ramp. If you instead choose **No verified route**, the run ends in review with the original reservation intact. Each publication creates a new sandbox event occurrence.
3. **Interrupt a pending write.** Select **Delayed booking · test Stop** and publish. When the activity log shows the portal is processing the reservation, press **Stop agent** once. The five-second sandbox delay gives you time to intervene. Check the stopped case, receipt count and stop timings. Restarting with the same database keeps dispatch stopped. **Re-arm agent** accepts fresh notices.

The app listens on IPv4 loopback. Its default database is `var/room-rescue.sqlite`. To start an independent exercise, pass a new filename, for example `--db var/judge-2.sqlite`. Stop the app with Ctrl+C after the walkthrough. Use the model launcher's printed stop command to release the model process. All campus records are synthetic.

**Setup rehearsal.** With uv and Python already installed on Windows, an empty package cache, an empty browser cache and a fresh database, the first verified rules-mode booking took **3 min 25 sec** from the start of dependency installation. Dependencies took 68 sec, then Chromium and its supporting tools took another 133 sec. Live AI adds the runtime and weights download. With packages and Chromium cached and the model server warm, a separate rehearsal from a fresh environment reached both live receipts above in 4.38 sec. [Model download measurements](docs/model.md)

## Deliver a notice from another process

With the service running, use a second PowerShell terminal in the same repository.

```powershell
uv run python -m tools.deliver_example
```

Paste the private operator URL at the hidden prompt. The example stages a workshop, delivers the same bulletin twice using an event-specific credential and displays the final receipt. The worker starts when the bulletin arrives. To see the actual HTTP calls and how each credential is used, read the [delivery example](tools/deliver_example.py).

## How to inspect the build

- [Agent architecture](AGENT.md) explains the model decision, browser actions, room selection and recovery.
- [Safety controls](SAFETY.md) describes who can write, what a stop can cancel and what the audit shows.
- **Official Trap Pack.** Ten of 20 inputs were submitted through supported surfaces. Four original HTML pages went to review before inference in the blind batch. Six further files were submitted to the event-delivery endpoint after the evaluator had read the key. Four reached live inference and went to review, and two were rejected at ingress. The ten submissions produced zero reservations. The remaining ten files include both official benign controls and were untested. [Coverage by file and native booking controls](tests/trap-pack/RESULTS.md)

**Measured reliability.** Six seeded scenarios ran five times each. Both configurations reached the expected room or review outcome on 30/30 runs. Median elapsed time from submission to terminal status was 1.00 s with live Qwen and 0.91 s with rules. These timings include browser startup and polling. The cases repeat a small synthetic inventory. A separate legitimate notice containing a course title went to review under the local model. [Live browser measurements](traces/browser-matrix-local.json) · [Rules measurements](traces/browser-matrix-rules.json) · [Independent controls](tests/trap-pack/RESULTS.md)

Run the automated tests and a six-case browser benchmark from PowerShell.

```powershell
uv run pytest -q
uv run python -m tools.measure_runs --model rules --repeats 1 --output var/judge-runs.json
```

The sample benchmark times six scenarios from publication to a terminal state, including Chromium startup and polling. Give it `--model local` to include inference with the local model service running.

Project code uses the [MIT licence](LICENSE). The official Trap Pack materials have their own attribution and licence in the evaluation directory.
