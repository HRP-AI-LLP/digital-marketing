# RNNoise model for voice recordings

`sh.rnnn` ("somnolent-hogwash", trained on general noise plus background voices) is one of Gregor Richards'
RNNoise models (https://github.com/GregorR/rnnoise-models, BSD-3-Clause like RNNoise itself), copied from
https://github.com/richardpl/arnndn-models. FFmpeg's `arnndn` filter uses it to keep the speaker's voice and remove
background noise and other voices from custom-voice recordings (services/voice_clone.py).
