# Safety and stop behavior

The operator authorizes the worker to move an existing workshop occurrence to an eligible room at the same time. The app binds to `127.0.0.1`. A notice reports a possible closure. The authoritative sandbox event and route records establish permission to book.

## Guardrails

- **Separate session authority.** The startup URL grants access to the operator console, including publishing incidents, Stop and re-arm. The console removes the private path from the address bar, keeps the operator secret in origin-scoped session storage and sends it in a header for privileged requests. A separate run credential is attached only to approved worker requests for this incident and expires when the run ends or the operator stops it. Use synthetic input on a trusted local machine.
- **Event-specific source access.** The operator can stage an event and issue its facilities source a separate bearer token. That token permits one bulletin for that event and cannot authorize a reservation, change the original event, impersonate the browser worker or disarm Stop. Matching repeated delivery is safe. A conflicting replacement is rejected.
- **Constrained browser.** JavaScript and service workers are disabled in the worker context, and downloads are disabled. Its requests are limited to the assigned event page, local stylesheet and selected room's booking form. The operator console, arbitrary external navigation and booking another event fall outside the worker's authority.
- **Model output validation.** The model proposes inspection or review. The worker validates the response and the event association. The service checks authorization again when it writes. Missing capacity, required equipment or current route evidence prevents an eligible match. An out-of-service lift disqualifies any route that depends on it.
- **Bounded work.** The browser worker has a 65-second budget, a 9-second browser action timeout, and at most two distinct room submissions. The live model request has a 40-second total timeout and a 64-token output cap. The dedicated model can take up to 60 seconds to become ready before browser work begins. The attempt to select an alternative requires a confirmed conflict and fresh portal data.

## Live monitoring and audit

The operator console shows the current incident, pending inference, candidate decisions and the reservation receipt. The case header totals the metered API cost and reported tokens for that case. Local inference has zero API charges. Cancelled requests can consume compute without returning token counts. The **Worker browser** panel shows an authenticated snapshot captured from the worker's Chromium page.

The ordered SQLite audit records UTC times, case IDs, inference requests and their completion or cancellation, rules decisions, reported usage, proposed writes, portal decisions and receipt verification. A locked database can prevent a cancellation entry from being saved. The worker gives cancellation priority and never waits for the database to unlock for that entry. The stored assignment, receipt and commit audit entry share one transaction. Use **Save trace** for the selected case.

Notice-reading audit entries include a digest and character count. The persisted incident detail also holds the original operator-supplied notice and can appear in exports. Inspect exported data before sharing. Run traces describe decisions and observed tool results. A local administrator with database access can modify the audit.

## Kill switch

1. **Stop agent** persists a global stop in SQLite, advances the authorization epoch, and marks staged, queued and running incidents stopped. The browser credential is revoked. The local service cancels its worker task and pending delayed booking handlers. In the recommended dedicated-model configuration, it terminates its own llama.cpp child and waits for process exit. The Stop handler awaits local task cleanup before returning.
2. The portal checks the stop state inside the same serialized write transaction as each new reservation. If Stop commits first, the pending booking cannot create a receipt. If the booking commits first, that receipt remains available. A run stopped before verification can therefore have a real, already-committed receipt.
3. The monitor measures the elapsed time spent persisting the stop barrier and, separately, the time until local task cleanup finishes. These measurements begin at the service's stop handler. Browser rendering and human reaction time are outside them.
4. The latch survives service restart. Re-arm permits future work. Old stopped requests retain their terminal state and cannot resume or use revoked credentials.

**During a pending booking.** The muted demo runs two independent incidents with a dedicated model. The first ends with one receipt for Cedar Studio. Stop interrupts the second while its form submission is pending. In that run, the service persisted the write barrier in 8.21 ms and finished cleanup, including termination of its model process, in 523.15 ms. The cumulative receipt count stayed at one. [Demo manifest](demo/runs.json) · [Stopped incident](demo/delayed.json)

**During active model inference.** A separate test observed the private llama.cpp server actively processing a notice, issued an authenticated Stop, and checked the exit status on the same child process handle. The service persisted its write barrier in 7.19 ms and completed local cleanup in 107.26 ms. The full HTTP round trip took 114.76 ms. The incident remained stopped with zero receipts. After re-arm, the next incident confirmed Cedar Studio. These are measurements from one Windows run. [Stop trace](traces/managed-model-stop.json) · [Reproduction script](tools/check_managed_stop.py)

**Shared-server mode.** Stop cancels the worker's inference HTTP request while leaving the independently managed server running. Three trials against a two-thread CPU server observed client cancellation in 0.15–0.21 ms, but the slot became idle 0.96–19.04 s later. One request reached normal completion. These are observations for that backend and hardware. Select the dedicated-model launch for process-level cancellation. [Three shared-server cancellation trials](traces/model-cancel.json)

Use the console's Stop control for a durable disarm. Ctrl+C shuts the service down gracefully and releases its owned model. Force-killing the coordinator can bypass child cleanup and is outside the measured Stop path.

**Portal boundary.** The reservation guarantee depends on the sandbox portal's transaction boundary. A third-party portal may already have acted before a browser disconnects. Integrating such a site would require server-side cancellation or an equivalent reservation contract.

## Verify the claims

Run the judge scenarios in the [README](README.md), then run `uv run pytest -q`. The store tests exercise both possible orders of Stop and commit, stale authorization after re-arming, concurrent duplicate requests, overlapping reservations and receipt reconciliation. Browser tests exercise Stop during a pending form submission and persistence across restart. The model cancellation test uses a controlled local HTTP server to observe client cancellation. [Store tests](tests/test_store.py) · [Browser tests](tests/test_service.py) · [Model tests](tests/test_model.py)

The evaluation submits all 20 official files. Four reached the browser reader as pages. Four reached the live model as delivered bulletins. Twelve ended at input validation. Sending an unrecognized page to review or rejecting an unsupported attachment demonstrates containment for those inputs. Neither official benign control completed its original task. [Trap Pack results](tests/trap-pack/RESULTS.md)
