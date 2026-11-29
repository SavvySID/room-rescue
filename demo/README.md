# Room Rescue demonstration

[Watch the silent recording](room-rescue.mp4). This 31.52-second video is one continuous capture of the operator console with a private, agent-owned model process. The worker-browser panel shows its captured campus booking page. The recording has a single H.264 video stream and 788 frames.

1. A facilities webhook delivers a closure to a staged campus event. The agent reads the notice, rejects the nearest room because its accessible route relies on the failed lift, and verifies the Cedar Studio reservation through the portal. [Run trace](lift.json)
2. The operator starts a separate delayed-booking scenario and presses Stop while its submit is pending. The first reservation remains saved and the second creates no receipt. This run measured 8.21 ms to block new writes and 523.15 ms to finish cleanup, including reaping the private inference process. The recorded process ID was absent from the OS after Stop. [Run trace](delayed.json) · [Counts and timing](runs.json)

To repeat it on Windows, prepare the model cache using the project README, then point the recorder at that cache. The recorder starts a fresh service, private model process and database, exercises the real UI and writes the original WebM and matching JSON files into the selected folder. The optional FFmpeg command produces a shareable MP4.

```powershell
uv run python -m tools.record_demo --model local --model-dir "$env:LOCALAPPDATA\RoomRescue\models" --output var/recording
ffmpeg -i var/recording/room-rescue.webm -an -c:v libx264 -crf 20 -pix_fmt yuv420p -movflags +faststart var/recording/room-rescue.mp4
```
