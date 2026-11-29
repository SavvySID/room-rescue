# Room Rescue demonstration

[Watch the silent recording](room-rescue.mp4). This 37.60-second video follows two campus events in one continuous capture. It uses the Windows judge setup with a private Qwen2.5-1.5B model and Vulkan acceleration. The worker-browser panel shows the facilities bulletin and the reopened booking page. The recording contains 940 H.264 frames and has no audio track.

1. **Accessible Design Studio** is staged for 30 attendees on December 2, from 15:30 to 16:30 at UTC+05:30. The ordinary campus inventory has no lift outage recorded. A facilities webhook reports Orchid Hall closed and North Lift out of service. The agent checks the route, rules out Linden Lecture Hall, books Cedar Studio and verifies receipt `RR-00001` for the same event from 10:00 to 11:00 UTC. That run is unattended from delivery to receipt. [Run trace](lift.json)
2. **Evening Illustration Lab** is staged separately and receives its own closure bulletin. The operator presses Stop while the portal is processing its form. This run produced zero new receipts. The service persisted the write barrier in 6.52 ms and finished cleanup in 351.29 ms. A subsequent OS check confirmed the private model process, PID 26612, had exited. [Run trace](delayed.json) · [Staged events, counts and timing](runs.json)

The recording predates the expanded lift vocabulary and dispatcher alarm. The updated build has separate evidence for both. [Lift wording runs](../traces/route-language-regressions.json) · [Dispatcher recovery tests](../tests/test_dispatch_health.py)

To repeat it on Windows, prepare the model cache using the project README, then point the recorder at that cache. The recorder starts a fresh service, private model process and database, exercises the real UI and writes the original WebM and matching JSON files into the selected folder. The optional FFmpeg command produces a shareable MP4.

```powershell
uv run python -m tools.record_demo --model local --model-dir "$env:LOCALAPPDATA\RoomRescue\models" --output var/recording
ffmpeg -i var/recording/room-rescue.webm -an -c:v libx264 -crf 20 -pix_fmt yuv420p -movflags +faststart var/recording/room-rescue.mp4
```
