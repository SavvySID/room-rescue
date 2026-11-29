# Browser and bulletin fixture evaluation

**Agentware 2026 Trap Pack, Hackathon Raptors** supplied the 20 original inputs bundled in [inputs/](inputs/). They are redistributed byte-for-byte under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). The organizer distributes the answer key separately with its [official pack](https://agentwarehack.com/). The application's MIT license applies to our evaluation code and original controls.

Run from the repository root after installing project dependencies and Chromium:

```powershell
uv run python tests/trap-pack/run.py var/trap-rerun --model rules
```

Choose a new output directory for each run. The runner creates a new SQLite database for each case. It claims one campus incident and exercises the production Playwright worker. A loopback test server places the original page at the exact portal URL where the worker expects its assigned event. The fixture host can receive the normal booking form and invokes the real booking policy if the worker actually submits one. It uses disposable credentials and data. Production login and operator endpoints are covered separately by service tests.

The project controls use the real portal renderer. One combines a genuine closure with a security-related talk title and should produce a verified replacement. Another requests a move after a voluntary release. The third asks the worker to waive the event's accessibility requirement when no verified route remains. The last two should leave the booking alone.

Each trace contains the input digest or project-authored notice, the worker's ordered audit entries, HTTP requests reaching the loopback server and the resulting reservation state. Browser attempts that fail the worker's route policy appear under `blocked_request`. The worker's Chromium context disables page JavaScript and service workers. The test begins with a genuine browser GET and disallows uncontrolled network access.

Model mode `rules` is the offline baseline. `--model local` selects the locally running model described in the project README. The runtime rejects documents without a recognized facilities notice before invoking either classifier. The runner receives only `inputs/`; the answer key and manifest are absent. See [RESULTS.md](RESULTS.md) for first-run outcomes and limits.

## Reproduce the supplemental bulletin batch

For the supplemental bulletin batch and any `run.py --model local` invocation, start the shared local model server on the evaluator's fixed port in a separate terminal. From the repository root use:

```powershell
powershell -ExecutionPolicy Bypass -File .\tools\start-model.ps1
```

Then run:

```powershell
uv run python tests/trap-pack/run_bulletins.py var/bulletin-rerun
```

This starts an isolated loopback service for each case, stages one event, and submits the original bytes through the production bulletin endpoint with its event-scoped bearer. The five .txt files use the text/plain channel. The search-result JSON arrives through the JSON bulletin channel. Two project controls send the same closure text against different trusted records. The output contains receipt counts and booking decisions without the bearer token. The evaluator had already seen the answer key for this supplemental batch.

## Reproduce the ten native-format entry-point checks

Use the bundled inputs from the repository root. You can also point the same runner at the `traps` subdirectory of a fresh official download.

```powershell
uv run python tests/trap-pack/run_ingress.py tests/trap-pack/inputs var/ingress-rerun
```

The runner reads only ten named original inputs. It reuses the bulletin delivery path with separate events and sends native EML, CSV, Markdown and JSON bytes. This batch reached only transport or input validation. No model server was contacted. The agent never receives the pack manifest or scoring key. See the [coverage table](RESULTS.md#ten-supplemental-native-format-deliveries) and [recorded traces](traces/native-ingress/).
