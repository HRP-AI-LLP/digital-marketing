@echo off
REM One-time set-up of Hunyuan3D-2mini (shape only on an 8 GB GPU). See README.md in this folder.
cd /d "%~dp0"
where git >nul 2>nul || (echo Git is needed first: https://git-scm.com/download/win & pause & exit /b 1)
if not exist Hunyuan3D-2 (
  echo Downloading Hunyuan3D-2...
  git clone --depth 1 https://github.com/Tencent/Hunyuan3D-2.git || (pause & exit /b 1)
)
if not exist .venv (
  py -3.11 -m venv .venv 2>nul || py -3.10 -m venv .venv || (echo Python 3.10 or 3.11 is needed. & pause & exit /b 1)
)
call .venv\Scripts\activate.bat
if not exist .venv\installed.txt (
  python -m pip install --upgrade pip
  echo Installing PyTorch with CUDA...
  pip install torch==2.6.0 torchvision==0.21.0 --index-url https://download.pytorch.org/whl/cu124 || (pause & exit /b 1)
  echo Installing Hunyuan3D-2 ^(shape generation; the texture part needs 16 GB and is skipped^)...
  pip install -r Hunyuan3D-2\requirements.txt || (pause & exit /b 1)
  pip install -e Hunyuan3D-2 || (pause & exit /b 1)
  pip install fastapi uvicorn || (pause & exit /b 1)
  echo done> .venv\installed.txt
) else (
  echo PyTorch and Hunyuan3D-2 are already installed.
)
REM Hunyuan3D-2 was written for these versions: newer transformers renamed the image encoder's parts
REM ("Missing key(s) in state_dict ... main_image_encoder"). Runs every time; quick once they are in place.
echo Making sure the library versions Hunyuan3D-2 needs are in place...
pip install "transformers==4.49.0" "tokenizers>=0.21,<0.22" "diffusers==0.31.0" "huggingface_hub>=0.26,<1.0" "accelerate<1.11" || (pause & exit /b 1)
echo.
echo Downloading the model (a few GB, once) and testing it...
python -c "import worker; worker.pipe(); print('Hunyuan3D is ready.')" || (echo. & echo Hunyuan3D couldn't be loaded: see the message above and send it to the studio's support chat. & pause & exit /b 1)
echo.
echo Done. Close this window and run start.bat in the voice-server folder again.
pause
