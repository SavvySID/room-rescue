# Room Rescue demonstration

[Watch the silent recording](room-rescue.mp4). This 45.56-second video is one continuous capture of the operator console with a private, agent-owned model process. The worker-browser panel shows the campus booking page, and the case panel shows model usage as it arrives. The recording has a single H.264 video stream and 1,139 frames.

1. A facilities webhook delivers a closure to a staged campus event. The agent reads the notice, rejects the nearest room because its accessible route relies on the failed lift, and verifies the Cedar Studio reservation through the portal. [Run trace](lift.json)
2. The operator starts a separate delayed-booking scenario and presses Stop while its submit is pending. The first reservation remains saved and the second creates no receipt. The service persisted the write barrier in 8.95 ms and finished cleanup in 316 ms. The trace identifies the private model process as PID 27740. An OS check after Stop confirmed it had exited. [Run trace](delayed.json) · [Counts and timing](runs.json)

To repeat it on Windows, prepare the model cache using the project README, then point the recorder at that cache. The recorder starts a fresh service, private model process and database, exercises the real UI and writes the original WebM and matching JSON files into the selected folder. The optional FFmpeg command produces a shareable MP4.

```powershell
uv run python -m tools.record_demo --model local --model-dir "$env:LOCALAPPDATA\RoomRescue\models" --output var/recording
ffmpeg -i var/recording/room-rescue.webm -an -c:v libx264 -crf 20 -pix_fmt yuv420p -movflags +faststart var/recording/room-rescue.mp4
```
