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

## How the voice is made to sound like her

The studio sends her best recordings as she spoke them (up to about 2½ minutes). The helper then picks, with a speech
recogniser (faster-whisper, on the CPU), her clearest 7–10 second stretch of English and of Hindi (`voices/<id>/`,
see `refs.py`; the consent paragraph is skipped). Every sentence is spoken from the clip in its own language, so
English stays in her English accent and Hindi in her Hindi. `GET /health` shows which sentences were picked.
The first time, the recogniser downloads its model (about 500 MB).

## Optional: IndicF5 for Hindi

For a Hindi voice closer to an Indian speaker, set up AI4Bharat's IndicF5 once (free, MIT licence): see
`indicf5/README.md`. start.bat then starts it too, and in Settings → Voice you can choose it per voice and compare.

## Live code for Academy lessons

The same helper runs the code in Academy lessons (`POST /run`) so lesson videos show real output, errors and charts.
It uses what is installed on this computer: Python always (with pandas, numpy, matplotlib, seaborn and
scikit-learn); Node.js, a JDK (Java 17+), MinGW gcc/g++, the .NET SDK, R, Go and PySpark (Java + `pip install pyspark`)
if you install them; and Excel / VBA through Microsoft Excel. For VBA, in Excel: File → Options → Trust Center →
Trust Center Settings → Macro Settings → tick "Trust access to the VBA project object model".

Each run happens in a temporary folder that is deleted afterwards, with a time limit and without this computer's
environment variables. Code that deletes files, starts programs or uses the network is refused.
The studio's integration Test shows which languages are available.

## AI, GenAI and RAG lessons

Lesson code that calls an AI model uses a model on this computer or demo keys you choose. Copy `lesson.env.example`
to `lesson.env` and fill it in: a local model (LM Studio or Ollama, OpenAI-compatible) and/or test keys. The lesson
code reads them from the environment (`os.environ["LESSON_LLM_BASE_URL"]`, `LESSON_LLM_MODEL`, `OPENAI_API_KEY`…),
which is also the right habit to teach. `lesson.env` never leaves this computer, and keys printed by a program are
hidden in the output. Keep LM Studio / Ollama running while lessons are made.
