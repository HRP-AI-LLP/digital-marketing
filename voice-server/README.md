# Custom voice server

Speaks the studio's voice-overs in a cloned voice, on this computer's NVIDIA GPU, with
[Chatterbox Multilingual](https://huggingface.co/ResembleAI/chatterbox) (MIT licence, free for commercial use;
English and Hindi). Only clone the voice of someone who has agreed to it: the studio records their consent.

1. Install Python 3.11 (tick "Add to PATH").
2. Double-click `start.bat`. The first start installs PyTorch and Chatterbox and downloads the model (about 5 GB in
   all, one time). When it says `Ready on cuda:0 …` it is listening on http://127.0.0.1:8765.
3. Cloudflare Zero Trust → Networks → Tunnels → your tunnel → Public hostname: `voice.hrpai.in` →
   `http://127.0.0.1:8765`. Protect it with an Access application and a service token (like ComfyUI).
4. Studio → Settings → Integrations → Add → **Custom voice server**: the https address and the service token. Test.
5. Studio → Settings → Voice: the speaker reads the script, upload the recording, then **Use for every voice-over**.

Leave the window open (or add it to Windows startup) so posts made at the daily run time get the voice. The voices
the studio sends are kept in the `voices` folder here.
