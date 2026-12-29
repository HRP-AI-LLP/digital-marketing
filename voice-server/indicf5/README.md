# IndicF5: a closer Hindi voice (optional)

IndicF5 is AI4Bharat's open-source text-to-speech model for Indian languages (MIT licence, free for commercial
use). When a voice uses "IndicF5 for Hindi" (Settings → Voice), her Hindi sentences are spoken by IndicF5 from a clip
of her own Hindi and its exact words; English sentences, and Hindi sentences that contain English words, stay with
Chatterbox (IndicF5 can't read Latin letters).

It runs in its own Python environment next to the main helper, on http://127.0.0.1:8766 (not published to the
internet: only the main helper talks to it).

## One-time set-up (about 20 minutes, 6 GB of downloads)

1. Install Git for Windows if you don't have it: https://git-scm.com/download/win (all the default options).
2. Install Python 3.10 if you can (https://www.python.org/downloads/release/python-31011/, tick "Add to PATH");
   Python 3.11, which the main helper already uses, also works.
3. Make a free Hugging Face account at https://huggingface.co/join and confirm the email.
4. Open https://huggingface.co/ai4bharat/IndicF5 while signed in and accept the terms ("Agree and access
   repository"). The model is free, but AI4Bharat asks you to share your contact details first.
5. Make an access token: https://huggingface.co/settings/tokens → Create new token → type "Read" → name it
   "IndicF5" → Create. Copy it (you paste it into the set-up window in step 7; never into the chat).
6. Close the voice server window if it is open.
7. Double-click `voice-server\indicf5\setup.bat`. When it asks for the token, paste it (right-click pastes in the
   window; nothing appears as you paste) and press Enter. Answer "n" if it asks to add it as a git credential.
   It downloads PyTorch and the model and ends with "IndicF5 is ready."
8. Double-click `voice-server\start.bat` as usual. It now also opens a small "IndicF5 helper" window. Leave both open.
9. In the studio: Settings → Voice → Harsha's voice → Voice model → "IndicF5 for Hindi". Use "Compare models" to
   hear the same Hindi line from each model, and keep whichever sounds most like her.

If the IndicF5 window isn't running, Hindi sentences simply fall back to Chatterbox.
