@echo off
REM One-time set-up of IndicF5 (AI4Bharat, MIT licence): a better Hindi voice. See README.md in this folder.
cd /d "%~dp0"
where git >nul 2>nul || (echo Git is needed first: https://git-scm.com/download/win & pause & exit /b 1)
if not exist .venv (
  echo Creating the IndicF5 Python environment...
  py -3.10 -m venv .venv 2>nul || py -3.11 -m venv .venv || (echo Python 3.10 or 3.11 is needed. & pause & exit /b 1)
)
call .venv\Scripts\activate.bat
if not exist .venv\installed.txt (
  python -m pip install --upgrade pip
  echo Installing PyTorch with CUDA...
  pip install torch==2.6.0 torchaudio==2.6.0 --index-url https://download.pytorch.org/whl/cu124 || (pause & exit /b 1)
  echo Installing IndicF5...
  pip install git+https://github.com/ai4bharat/IndicF5.git fastapi uvicorn soundfile huggingface_hub || (pause & exit /b 1)
  echo done> .venv\installed.txt
) else (
  echo PyTorch and IndicF5 are already installed.
)
REM IndicF5's code needs transformers 4.x (version 5 loads models in a way it doesn't support)
echo Making sure the library versions IndicF5 works with are installed...
pip install -q "transformers==4.49.0" "tokenizers<0.22" "huggingface_hub<1.0" "datasets<4" "accelerate<1.11" || (pause & exit /b 1)
echo.
echo Signing in to Hugging Face. Paste your Hugging Face access token when asked and press Enter.
echo (Right-click pastes. Nothing is shown while you paste. Answer n if it asks about a git credential.)
hf auth whoami >nul 2>nul && (echo Already signed in to Hugging Face.) || (hf auth login || huggingface-cli login || (echo Sign-in failed. & pause & exit /b 1))
hf auth whoami
echo.
echo Downloading the model (about 1.4 GB) and testing it...
python -c "from transformers import AutoModel; AutoModel.from_pretrained('ai4bharat/IndicF5', trust_remote_code=True); print('IndicF5 is ready.')" || (echo. & echo IndicF5 couldn't be loaded: see the message above. If it says "gated repo" or 401, open https://huggingface.co/ai4bharat/IndicF5 signed in with the same account as the token and click Agree and access repository, then run setup.bat again. & pause & exit /b 1)
echo.
echo Done. Close this window and run start.bat in the voice-server folder again.
pause
