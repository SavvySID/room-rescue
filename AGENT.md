# How Room Rescue works

**Track 4 · Browser Agent.** A campus scheduler authorizes moving one workshop occurrence when facilities confirms its room is closed. The agent has to preserve the time, attendee capacity, equipment and step-free access, and return a verifiable room and route. The judge sandbox supplies synthetic facilities and reservation records.

## From notice to receipt

1. A facilities source delivers a notice to its assigned event, or an operator publishes one directly from the console. SQLite queues the occurrence. A single dispatcher claims queued work and issues a short-lived credential scoped to that incident.
2. Python and async Playwright launch a headless Chromium context. The worker reads the visible notice and the assigned event details from the rendered campus portal. A structured model call proposes either inspecting the assigned event or sending it to review.
3. The worker cross-checks the portal's closure record and original room. It reads room availability for the full event interval, capacity, equipment, route evidence, route dependencies and distance. The nearest eligible room wins, with room ID breaking distance ties.
4. The worker submits the selected room using the portal's booking form. The portal rechecks eligibility, reservation version, interval occupancy and run authorization in a SQLite write transaction. It records the room change and receipt together.
5. The worker reopens the event. It checks the receipt against the event occurrence, room, original time and expected access route. A successful run finishes with a durable receipt. If evidence is incomplete, the case ends in review with its reason.

## What uses AI

In **local** mode, Qwen2.5-1.5B-Instruct runs through llama.cpp. The browser supplies the event ID, event name and original room from the assigned portal record, alongside the untrusted bulletin. The model answers one question: does the bulletin establish that this room is unavailable for this event? The worker validates a constrained yes/no response and sends uncertain or malformed responses to review. The model never receives the portal's closure flag, room inventory, booking credentials or authority to write. Even after a positive decision the portal must independently confirm the closure.

With `--model-dir`, the dispatcher starts its own llama.cpp child from the prepared model cache, checks its identity on a private loopback port and uses a per-launch bearer token. The child stays warm across incidents until the operator stops the agent or the service shuts down gracefully. After re-arming, a fresh incident starts a new child. For a shared development server, `--model local` without a model directory connects to the separately managed server.

The local CLI starts in **rules** mode unless a model or model directory is selected. Its deterministic notice classifier uses the same browser worker, eligibility logic and portal as the Qwen demo. Both modes matched on the six seeded scenarios. New bulletin wording can produce different decisions. Model usage records elapsed time and any prompt/completion counts returned by the local server. Local inference incurs $0 in metered API charges. [Model setup and evaluation](docs/model.md) · [Run both modes](README.md#judge-quickstart)

## External trigger and permissions

The operator's `POST /api/events` stages one event and its trusted facilities record before a bulletin arrives. It accepts the scenario, attendance, an optional event name and an optional start/end pair. The portal normalizes those times to UTC and checks occupancy for the full interval. The response contains an incident ID, notice URL and event-specific delivery token. The facilities source posts a UTF-8 `text/plain` bulletin or JSON `{"notice":"…"}` to that URL using `Authorization: Bearer <delivery_token>`. This credential authorizes delivery to one staged incident. Replaying the same bulletin preserves the original incident and receipt. A different second bulletin is rejected. The local launcher rotates delivery credentials on restart. Hosted delivery credentials survive restarts with the same operator secret. Rotating that secret revokes existing operator and delivery links. An authenticated operator can issue a fresh credential with `POST /api/events/{id}/delivery`.

The operator's direct `POST /api/incidents` route creates a case with a notice immediately, which is also what the console's **Publish closure notice** control does. Both operator routes accept an optional `Idempotency-Key`. Reusing the key for an identical payload returns the existing occurrence. A conflicting payload is rejected. [Runnable delivery example](tools/deliver_example.py)

## Failure handling

| Event | Agent behavior |
|---|---|
| The organizer releases the original room voluntarily | The recorded closure check prevents an automatic move. |
| A new bulletin identifies a known lift by name, alias or registered location | Exclude rooms dependent on that lift. Choose an independently verified route if available. An unresolved access reference goes to review before submission. |
| Route evidence expires or the campus record lists a failed lift | Withhold rooms whose only step-free route depends on that evidence or lift. |
| A second coordinator takes the selected room | Reopen the event after the conflict, check fresh inventory, and try one other eligible candidate. |
| A booking is saved but its response is lost | Read the actual reservation before considering another write. The incident can have one saved relocation receipt. |
| The service restarts during a run | Revoke the old run authorization and requeue unfinished running work. A new browser session checks for a saved receipt before acting. |
| The dispatcher exits while claiming an incident | Display **Dispatcher unavailable**, refuse new work and keep Stop available. Restart with the same database to reconcile the queue after inspecting storage. |
| The operator stops dispatch | Revoke worker authority, cancel pending work, mark affected runs stopped and keep any earlier committed receipt visible. |

## Implementation map

| Component | Responsibility |
|---|---|
| [Service](rescue/service.py) | Operator endpoints, incident queue, worker session, stop and re-arm. |
| [Browser worker](rescue/worker.py) | Page reads, network restrictions, bounded candidate selection, submit and independent read-back. |
| [Model](rescue/model.py) | Local inference, schema validation and the separately selected rules baseline. |
| [Model runtime](rescue/runtime.py) | Start, authenticate and terminate the inference process owned by this service. |
| [Portal store](rescue/store.py) | Authoritative facility records, interval conflicts, transactional commit, durable stop and ordered audit. |
| [Views](rescue/views.py) | Operator console and the separately authorized campus portal. |

## Operating limits

One host, one dispatcher, one trusted campus portal. Facilities evidence and route data are synthetic. A new notice in the console creates a new occurrence even if its text matches an earlier notice. Integrations can supply an `Idempotency-Key` when creating an occurrence to identify a repeated upstream request. Recovery handles repeated booking attempts for the same incident. A real deployment needs an authenticated facilities feed with stable event IDs and a reservation service offering equivalent policy and transaction guarantees.
