# Stable Fast 3D: the best 3D models from an image (optional)

Stable Fast 3D (Stability AI) makes a clean, textured 3D model from one picture in about a second on your GPU. It is
free under Stability AI's Community Licence for organisations with less than USD 1M annual revenue (register at
https://stability.ai/community-license-agreement if asked). When it is running, the studio uses it first.

It needs two small parts compiled on your computer, so it needs Microsoft's C++ build tools and NVIDIA's CUDA toolkit
once. About 30 minutes and 12 GB of downloads in all.

## One-time set-up

1. **Visual Studio Build Tools 2022** (free): https://visualstudio.microsoft.com/visual-cpp-build-tools/ → Download →
   in the installer tick **"Desktop development with C++"** → Install (about 7 GB). Restart the computer afterwards.
2. **NVIDIA CUDA Toolkit 12.4** (free, matches the PyTorch the helper uses):
   https://developer.nvidia.com/cuda-12-4-0-download-archive → Windows → x86_64 → your Windows version → exe (local) → install with
   the default ("Express") options. Your GPU driver stays as it is if it is newer.
3. **Accept the model's licence**: open https://huggingface.co/stabilityai/stable-fast-3d signed in to Hugging Face
   (the same account as for IndicF5) and fill in the short form.
4. Close the voice server window, then double-click `voice-server\sf3d\setup.bat`. It ends with
   "Stable Fast 3D is ready." (You are already signed in to Hugging Face from IndicF5.)
5. Run `voice-server\start.bat` as usual: a small "Stable Fast 3D helper" window opens too.

The model loads on the GPU only when a 3D model is being made and is freed after 3 idle minutes, so it shares the
GPU with the voice and ComfyUI.
