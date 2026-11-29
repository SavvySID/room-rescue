# Browser runs

Each timing starts at publication of a notice and ends when the operator API reports a terminal status. The observer polls every 100 ms. Each model mode uses one fresh local service and database. The browser creates and verifies real sandbox reservations in every eligible case. These fixtures are project tests. The [official Trap Pack results](../tests/trap-pack/RESULTS.md) are evaluated separately.

| Local Windows run | Expected outcomes | Median | 95th percentile, nearest rank |
|---|---:|---:|---:|
| [Live local model, externally managed warm server](browser-matrix-local.json) | 30/30 | 1.046 s | 1.547 s |
| [Rules baseline](browser-matrix-rules.json) | 30/30 | 0.883 s | 1.031 s |

The six scenarios were normal closure, lift outage, unavailable accessible route, voluntary release, another coordinator taking the first choice, and lost booking confirmation. Each ran five times. The checks compare both final status and the room in the saved receipt. The live runs consumed 4,605 prompt tokens and 389 completion tokens. These runs used a warm inference server on a shared development machine. Repeating the same six inputs measures repeatability on those inputs.

Two earlier failures are preserved. In the [first booking integration](first-integration.json), an HTTP 403 interrupted the form submit and the agent sent the case to review with no reservation. In an [early live-model run](first-live-review.json), a valid lift notice was misclassified and the case also went to review. See the [recorded verified booking and interrupted submit](../demo/README.md) for the corrected behavior.

```powershell
uv run python -m tools.measure_runs --model rules --repeats 5 --output var/measure-rules.json
uv run python -m tools.measure_runs --model local --repeats 5 --output var/measure-local.json
```
