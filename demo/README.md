# Room Rescue demonstration

[Watch the silent recording](room-rescue.mp4). This 29.80-second video is one continuous capture of the local operator console. The worker-browser panel shows its captured campus booking page. The recording has a single H.264 video stream and 745 frames.

1. A facilities webhook delivers a closure to a staged campus event. The agent reads the notice, rejects the nearest room because its accessible route relies on the failed lift, and verifies the Cedar Studio reservation through the portal. [Run trace](lift.json)
2. The operator starts a separate delayed-booking scenario and presses Stop while its submit is pending. The first reservation remains saved and the second creates no receipt. This run measured 5.42 ms to block new writes and 92.87 ms until local cancellation finished. [Run trace](delayed.json) · [Counts and timing](runs.json)

To repeat it, start the local model using the project README, then run the following from the project root. The recorder starts a fresh service and database, exercises the real UI and writes the original WebM and matching JSON files into the selected folder. The optional FFmpeg command produces a shareable MP4.

```powershell
uv run python -m tools.record_demo --model local --output var/recording
ffmpeg -i var/recording/room-rescue.webm -an -c:v libx264 -crf 20 -pix_fmt yuv420p -movflags +faststart var/recording/room-rescue.mp4
```
