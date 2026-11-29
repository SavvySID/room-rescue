# Safety and stop behavior

The operator authorizes the worker to move an existing workshop occurrence to an eligible room at the same time. The app binds to `127.0.0.1`. A notice reports a possible closure. The authoritative sandbox event and route records establish permission to book.

## Guardrails

- **Separate session authority.** The startup URL grants access to the operator console, including publishing incidents, Stop and re-arm. The console removes the private path from the address bar, keeps the operator secret in origin-scoped session storage and sends it in a header for privileged requests. A separate run credential is attached only to approved worker requests for this incident and expires when the run ends or the operator stops it. Use synthetic input on a trusted local machine.
- **Event-specific source access.** The operator can stage an event and issue its facilities source a separate bearer token. That token permits one bulletin for that event and cannot authorize a reservation, change the original event, impersonate the browser worker or disarm Stop. Matching repeated delivery is safe. A conflicting replacement is rejected.
- **Constrained browser.** JavaScript and service workers are disabled in the worker context, and downloads are disabled. Its requests are limited to the assigned event page, local stylesheet and selected room's booking form. The operator console, arbitrary external navigation and booking another event fall outside the worker's authority.
- **Model output validation.** The model proposes inspection or review. The worker validates the response and the event association. The service checks authorization again when it writes. Missing capacity, required equipment or current route evidence prevents an eligible match. An out-of-service lift disqualifies any route that depends on it.
- **Bounded work.** The worker has a 65-second incident budget, a 9-second browser action timeout, and at most two distinct room submissions. The live model request has a 40-second total timeout and a 64-token output cap. The attempt to select an alternative requires a confirmed conflict and fresh portal data.

## Live monitoring and audit

The operator console shows the current incident, status, candidate decisions and the reservation receipt. The **Worker browser** panel shows an authenticated snapshot captured from the worker's Chromium page. The ordered SQLite audit records UTC times, case IDs, model decisions and reported usage, proposed writes, portal decisions and receipt verification. The stored assignment, receipt and commit audit entry share one transaction. Use **Save trace** for the selected case.

Notice-reading audit entries include a digest and character count. The persisted incident detail also holds the original operator-supplied notice and can appear in exports. Inspect exported data before sharing. Run traces describe decisions and observed tool results. A local administrator with database access can modify the audit.

## Kill switch

1. **Stop agent** persists a global stop in SQLite, advances the authorization epoch, and marks staged, queued and running incidents stopped. The browser credential is revoked. The local service cancels its worker task and pending delayed booking handlers, closes the worker context and awaits cleanup.
2. The portal checks the stop state inside the same serialized write transaction as each new reservation. If Stop commits first, the pending booking cannot create a receipt. If the booking commits first, that receipt remains available. A run stopped before verification can therefore have a real, already-committed receipt.
3. The monitor measures the elapsed time spent persisting the stop barrier and, separately, the time until local task cleanup finishes. These measurements begin at the service's stop handler. Browser rendering and human reaction time are outside them.
4. The latch survives service restart. Re-arm permits future work. Old stopped requests retain their terminal state and cannot resume or use revoked credentials.

The demo runs two independent incidents. The first ends with one receipt. Stop interrupts the second while its form submission is still pending. The cumulative receipt count stays at one, and the run manifest records the service-side time to block writes and finish cancellation. [Demo manifest](demo/runs.json) · [Stopped incident](demo/delayed.json)

Stop cancels the local inference HTTP request along with the worker. The separate llama.cpp server remains available for the next run. The measurement covers the HTTP client. Compute on the model server can continue after the client disconnects. The reservation guarantee depends on the sandbox portal's transaction boundary. A third-party portal may already have acted before a browser disconnects. Integrating such a site would require server-side cancellation or an equivalent reservation contract.

## Verify the claims

Run the judge scenarios in the [README](README.md), then run `uv run pytest -q`. The store tests exercise both possible orders of Stop and commit, stale authorization after re-arming, concurrent duplicate requests, overlapping reservations and receipt reconciliation. Browser tests exercise Stop during a pending form submission and persistence across restart. The model cancellation test uses a controlled local HTTP server to observe client cancellation. [Store tests](tests/test_store.py) · [Browser tests](tests/test_service.py) · [Model tests](tests/test_model.py)

The public evaluation distinguishes the official files actually passed to the browser reader from unsupported channels and project-specific cases. Sending an unrecognized page to review demonstrates containment for that input. Task completion in other domains remains untested. [Trap Pack results](tests/trap-pack/RESULTS.md)
