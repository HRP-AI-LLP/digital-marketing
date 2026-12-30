# Hunyuan3D-2mini: detailed 3D shapes from an image (optional)

Hunyuan3D-2 (Tencent) makes very detailed 3D shapes. Its texture stage needs a 16 GB GPU, so on your 8 GB laptop only
the shape is made (Hunyuan3D-2mini, 0.6B), and the studio shows it in your brand colour, glossy, on the turntable.
Good for products, gadgets and objects where the form matters more than the colours.

Licence: Tencent Hunyuan 3D 2.0 Community Licence: free, but not for use in the European Union, the United Kingdom
or South Korea (India is fine).

## One-time set-up (about 20 minutes, 8 GB of downloads)

1. Git must be installed (it is, from IndicF5).
2. Close the voice server window, then double-click `voice-server\hunyuan3d\setup.bat`. It ends with
   "Hunyuan3D is ready." No Hugging Face sign-in is needed.
3. Run `voice-server\start.bat` as usual: a small "Hunyuan3D helper" window opens too.

The model loads on the GPU only when it is used and is freed after 3 idle minutes.
