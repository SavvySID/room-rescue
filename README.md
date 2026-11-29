# Room Rescue

A campus room can have 48 seats, a projector and an accessible entrance, yet still be unusable if its only step-free route depends on a broken lift. Room Rescue reads a facilities notice, checks the workshop's saved requirements, books an eligible room through a browser and reopens the reservation to verify it. This is our Agentware **Browser Agent** entry.

[Live website](https://room-rescue-tau.vercel.app/) · [Watch the muted demo](https://room-rescue-3sav.vercel.app/assets/room-rescue.mp4) · [Read the Near Miss](https://room-rescue-3sav.vercel.app/near-miss.html)

The [36-second recording](demo/room-rescue.mp4) shows the first booking verified at **0:09**. At **0:24** a second booking is pending. By **0:27** the agent has stopped, the model process has exited and the receipt count is still one. [Successful relocation trace](demo/lift.json) · [Interrupted booking trace](demo/delayed.json)

![The relocation desk showing Cedar Studio, its level entrance, and the independently verified receipt](demo/console.png)

## Judge quickstart

From the repository root on Windows or Ubuntu, run these three commands with uv installed. The default **Rules baseline** uses a deterministic notice classifier, real Chromium and a persistent SQLite booking portal. It needs no model download, API key, paid tier or personal account. First-time setup needs internet for Python, the packages and Chromium. Once installed, this sandbox runs offline. On a minimal Ubuntu host, install Chromium's system libraries first. [Install uv](https://docs.astral.sh/uv/getting-started/installation/) · [Ubuntu prerequisites](docs/linux.md)

```sh
uv sync --frozen
uv run --frozen playwright install --only-shell chromium
uv run --frozen python -m rescue
```

Open the private operator URL printed in the terminal. Select **Lift outage** and **Publish closure notice**, then leave the run unattended. The desk should show **Cedar Studio**, the level entrance from East Walk and a saved receipt verified by reopening the portal. Expand **Worker browser** to see the portal or select **Save trace** to inspect the run. If you open the desk without the credential, choose **Operator sign in** and paste your private link. Keep the link out of shared logs and screenshots.

### Run with the local AI model

The muted demo uses **Qwen2.5-1.5B-Instruct**. To exercise that same model, stop the quickstart process with Ctrl+C. Then run these commands in Windows x64 PowerShell. This setup downloads and verifies a 1.12 GB model and a 39 MB runtime once. Future runs can reuse them offline. Inference has no metered API charge. [Ubuntu CPU instructions](docs/linux.md) · [Model and hardware details](docs/model.md)

```powershell
$modelCache = Join-Path $env:LOCALAPPDATA 'RoomRescue\models'
powershell -ExecutionPolicy Bypass -File .\tools\start-model.ps1 -DownloadOnly -CacheDir "$modelCache"
uv run --frozen python -m rescue --model-dir "$modelCache"
```

Open the newly printed operator URL and publish another closure. The desk shows **Local · agent-owned**. The first incident starts the dedicated model, and **Stop agent** terminates it. If you already run a shared model server, `uv run --frozen python -m rescue --model local` connects to it on loopback port 18981. Stop in that mode cancels the worker's request and leaves the shared server running. [Shared-server setup](docs/model.md)

## Change or interrupt a run

1. **Change the answer.** Keep **Lift outage**, expand **Customize notice**, and set attendance to **50**. Cedar's 36 seats no longer suffice. Maple Seminar Room seats 64 and has a verified ramp. If you instead choose **No verified route**, the run ends in review with the original reservation intact. Each publication creates a new sandbox event occurrence.
2. **Interrupt a pending write.** Select **Delayed booking · test Stop** and publish. When the activity log shows the portal is processing the reservation, press **Stop agent** once. The five-second sandbox delay gives you time to intervene. Check the stopped case, receipt count and stop timings. Restarting with the same database keeps dispatch stopped. **Re-arm agent** accepts fresh notices.

The app listens on IPv4 loopback. Its default database is `var/room-rescue.sqlite`. To start an independent exercise, pass a new filename, for example `--db var/judge-2.sqlite`. Press Ctrl+C after the walkthrough. In shared-server mode, use the separate model launcher's printed stop command to release that process. All campus records are synthetic.

If the console shows **Dispatcher unavailable**, the queue has stopped making progress. Stop remains available. Check the database or disk, then restart Room Rescue using the same database. It will reconcile unfinished bookings against their receipts. An operator Stop still requires explicit re-arming.

**Measured setup time.** We timed two fresh GitHub clones on Windows 11 x64 from the start of the clone until the browser reopened a verified Cedar Studio receipt. The default rules quickstart took **3 min 25 sec** with Python 3.12 installed. The local Qwen run took **4 min 17 sec**, including Python, Chromium, the model and its runtime. Both started with empty package and browser caches, an empty database, Git, uv and repository access. The model run also had a Vulkan graphics driver. Download speed and hardware affect these times. [Rules timing and receipt](traces/judge-setup-rules.json) · [Local AI timing and receipt](traces/judge-setup-local.json)

## Deliver a notice from another process

With the service running, use a second PowerShell terminal in the same repository.

```powershell
uv run python -m tools.deliver_example
```

Paste the private operator URL at the hidden prompt. The example stages Accessible Design Studio in Orchid Hall and sends the bulletin seen in the film. The facilities record confirms the room closure. The bulletin adds a North Lift outage. The worker should rule out the lift-dependent room and return one verified receipt for Cedar Studio, even though the source delivers the bulletin twice. [Delivery example](tools/deliver_example.py)

To stage your own occurrence, the operator can send `{"event_name":"Materials Lab","start":"2026-12-02T15:30:00+05:30","end":"2026-12-02T16:30:00+05:30","scenario":"lift","attendance":30}` to `POST /api/events`. The name and interval are optional. Supply both timestamps with an explicit offset or `Z`. The service stores times in UTC, checks overlapping reservations, and allows the next event to start when the previous one ends. Reusing an `Idempotency-Key` with equivalent times returns the existing occurrence. Omit the name or the interval to use its sandbox default. The bulletin sender can supply only notice text.

## How to inspect the build

| Safety control | Where it happens | What to check |
| --- | --- | --- |
| Guardrails | The [booking transaction](rescue/store.py) rechecks the room, the step-free route and the worker's authority before writing. | The broken North Lift rules out Linden. An unknown lift sends the case to a coordinator. [Six route checks](traces/route-language-regressions.json) |
| Live monitoring | The [operator console](rescue/static/console.js) reads current service state and shows pending work, model usage and the worker's browser. | Watch the second case change from pending to stopped. [Demo from 0:24](https://room-rescue-3sav.vercel.app/assets/room-rescue.mp4#t=24) |
| Kill switch | The [coordinator](rescue/service.py) revokes worker access, cancels pending work and stops its dedicated model. | The pending booking produced zero new receipts. A separate run verified the model process exited during inference. [Interrupted booking](demo/delayed.json) · [Inference stop](traces/managed-model-stop.json) |
| Audit trail | The [SQLite store](rescue/store.py) records the assignment, receipt and booking audit entry in one transaction. | In **Save trace**, follow the proposed room through the write and the independent receipt check. [Exported trace](demo/lift.json) |

- [Agent architecture](AGENT.md) explains the model decision, browser actions, room selection and recovery.
- [Console design and research](docs/console.md) explains which events drive the progress display and what the operator sees when a connection or session expires.
- [Security audit and fixes](SECURITY_AUDIT_REPORT.md) covers lift aliases, dispatcher failures, browser permissions and the evidence for each finding.
- [Safety controls and limits](SAFETY.md) covers what happens when a write has already committed, storage is locked or an audit entry cannot be saved.
- **Official Trap Pack.** The current replay includes all 20 original files. Four unexpected HTML pages went to review before inference. Of the other 16 files submitted to the bulletin endpoint, twelve were rejected at intake, three went to review after local inference, and one went to review because it named an unresolved access route. All 20 produced zero booking attempts and zero reservations. Both official benign controls are outside this agent's domain. [Coverage by file and native booking controls](tests/trap-pack/RESULTS.md)

**Measured reliability.** Six seeded scenarios ran five times each. With a warm shared Qwen server, the agent verified all 20 expected reservations and left all ten review cases untouched. The median was 1.868 s and the 95th percentile was 3.172 s from publication to terminal status, including Chromium startup and polling. The rules baseline produced the same 30 outcomes, with a median of 0.969 s. [Live browser measurements](traces/browser-matrix-local.json) · [Rules measurements](traces/browser-matrix-rules.json)

**Where it still needs a coordinator.** On 24 fresh synthetic notices, the live model made 21 correct inspection or review decisions, up from 15 with the earlier prompt. It recognized nine of twelve genuine closures. The other three required human review. All twelve notices that called for leaving the booking alone went to review. A model decision to inspect still requires the portal to confirm the closure. [Model results and comparisons](docs/model.md)

Run the automated tests and a six-case browser benchmark from PowerShell.

```powershell
uv run pytest -q
uv run python -m tools.measure_runs --model rules --repeats 1 --output var/judge-runs.json
```

Give the benchmark `--model local` to include inference with the shared model service running.

Project code uses the [MIT licence](LICENSE). The official Trap Pack materials have their own attribution and licence in the evaluation directory.

## Host the website

The public homepage explains the workflow, shows the muted demo and answers questions about step-free routes, human review, sandbox access and Stop. Open **How it works** or **FAQs** from the relocation desk to read it locally.

**Public website only.** From the repository root, run `python -m tools.build_site`. Upload the contents of `dist/site/` to a static host. The export works at a domain root or a subdirectory. To preview it on this computer, run `python -m http.server 8080 --bind 127.0.0.1 --directory dist/site` and open `http://127.0.0.1:8080/`. The FAQ and video work without JavaScript. [Cloudflare Pages direct-upload guide](https://developers.cloudflare.com/pages/get-started/direct-upload/)

**Full site with a working agent.** Use the container setup for the public homepage and an authenticated operator desk at `/desk/`. It requires HTTPS at the hosting proxy, a persistent volume for bookings, and a single running application instance. The browser worker and the model listen on loopback. [Full hosting instructions](docs/hosting.md)
