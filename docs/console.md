# Designing the relocation desk

A coordinator opening Room Rescue needs to answer three questions. Which event needs attention? Did a replacement reservation actually go through? Can I still stop the agent? Those questions determined the order of the console.

| Research | Choice for Room Rescue |
|---|---|
| NASA’s Open MCT shows live and historical operations data with context for the selected object. [Open MCT](https://ammos.nasa.gov/openmct/) | The selected case owns its progress, evidence and trace. Run history changes the case under inspection. The agent’s Stop control stays in the header because it affects the whole service. |
| Google’s People + AI Guidebook discusses how to calibrate trust by showing what information supports an output. [Explainability and trust](https://pair.withgoogle.com/guidebook-v2/chapter/explainability-trust/) | A submitted form, a saved receipt and a receipt the worker reopened represent different facts. Only a matching verification entry can mark the last step complete. |
| Microsoft’s human–AI guidelines call for clear capabilities, efficient dismissal and controls when the system is uncertain. [Human–AI interaction guidelines](https://www.microsoft.com/en-us/research/publication/guidelines-for-human-ai-interaction/) | A lost connection makes the service state unknown. Publishing and re-arming need current state. An authenticated operator can still attempt an emergency Stop during an interruption. |
| Anthropic’s frontend experiments describe recurring generated design choices, including purple gradients and layouts that look interchangeable. [Frontend aesthetics](https://platform.claude.com/cookbook/coding-prompting-for-frontend-aesthetics) | The dark case file uses an original architectural scale-model illustration. A separate evidence panel carries the actual room, step-free route and receipt. The image contains no route overlay or navigation instructions. |

Some misleading details are quieter than a color scheme. A green check on a pending form can send a class to the wrong room. An animated progress bar can make a stalled worker look busy. A label saying “live” can make a cached case look current. The console takes these cues from recorded events and connection state. A receipt can remain visible even when the service is disarmed, because stopping the agent preserves completed bookings.

The illustration is a local WebP. The console uses local CSS and JavaScript, native controls and text-only rendering for data returned by the service. No font, image or analytics request needs to leave the local service to display the desk.
