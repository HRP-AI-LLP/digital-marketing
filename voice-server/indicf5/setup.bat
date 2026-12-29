@echo off
REM One-time set-up of IndicF5 (AI4Bharat, MIT licence): a better Hindi voice. See README.md in this folder.
cd /d "%~dp0"
where git >nul 2>nul || (echo Git is needed first: https://git-scm.com/download/win & pause & exit /b 1)
if not exist .venv (
  echo Creating the IndicF5 Python environment...
  py -3.10 -m venv .venv 2>nul || py -3.11 -m venv .venv || (echo Python 3.10 or 3.11 is needed. & pause & exit /b 1)
)
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip
echo Installing PyTorch with CUDA...
pip install torch==2.6.0 torchaudio==2.6.0 --index-url https://download.pytorch.org/whl/cu124 || (pause & exit /b 1)
echo Installing IndicF5...
pip install git+https://github.com/ai4bharat/IndicF5.git fastapi uvicorn soundfile "huggingface_hub[cli]" || (pause & exit /b 1)
echo.
echo Now sign in to Hugging Face. Paste your Hugging Face access token when asked (it is not shown as you type).
huggingface-cli login
echo.
echo Downloading the model and testing it...
python -c "from transformers import AutoModel; AutoModel.from_pretrained('ai4bharat/IndicF5', trust_remote_code=True); print('IndicF5 is ready.')" || (echo The download failed: did you accept the terms on huggingface.co/ai4bharat/IndicF5 with the same account? & pause & exit /b 1)
echo.
echo Done. Close this window and run start.bat in the voice-server folder again.
pause
