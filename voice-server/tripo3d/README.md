# TripoSR: 3D models from an image (optional)

TripoSR (Stability AI and Tripo AI, MIT licence, free for commercial use) turns one picture — a product photo, a
logo, an illustration — into a textured 3D model in a few seconds on your GPU. In the studio: Media → 3D → "3D model
turntable" → **Make 3D from an image**. The model is saved to your Media library and spins in 3D posts and videos.

It runs in its own Python environment next to the main helper, on http://127.0.0.1:8767 (only the main helper talks
to it; nothing new is published to the internet).

## One-time set-up (about 15 minutes, 5 GB of downloads)

1. Git for Windows must be installed (you installed it for IndicF5).
2. Close the voice server window if it is open.
3. Double-click `voice-server\tripo3d\setup.bat`. It downloads TripoSR, PyTorch and the model and ends with
   "TripoSR is ready." No Hugging Face sign-in is needed.
4. Double-click `voice-server\start.bat` as usual. It now also opens a small "TripoSR helper" window. Leave it open.

Best results: one object, centred, on a plain background (the background is removed automatically), photographed
from slightly above. People and thin objects come out rough; products, logos, mascots and gadgets work well.
