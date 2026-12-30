@echo off
REM One-time set-up of TripoSR (MIT licence): turns an image into a 3D model. See README.md in this folder.
cd /d "%~dp0"
where git >nul 2>nul || (echo Git is needed first: https://git-scm.com/download/win & pause & exit /b 1)
if not exist TripoSR (
  echo Downloading TripoSR...
  git clone --depth 1 https://github.com/VAST-AI-Research/TripoSR.git || (pause & exit /b 1)
)
if not exist .venv (
  echo Creating the TripoSR Python environment...
  py -3.11 -m venv .venv 2>nul || py -3.10 -m venv .venv || (echo Python 3.10 or 3.11 is needed. & pause & exit /b 1)
)
call .venv\Scripts\activate.bat
if not exist .venv\installed.txt (
  python -m pip install --upgrade pip
  echo Installing PyTorch with CUDA...
  pip install torch==2.6.0 torchvision==0.21.0 --index-url https://download.pytorch.org/whl/cu124 || (pause & exit /b 1)
  echo Installing TripoSR's packages ^(without torchmcubes: scikit-image stands in, no compiler needed^)...
  pip install omegaconf==2.3.0 einops==0.7.0 "transformers==4.49.0" "huggingface_hub<1.0" trimesh rembg onnxruntime scikit-image imageio[ffmpeg] fastapi uvicorn || (pause & exit /b 1)
  echo done> .venv\installed.txt
) else (
  echo PyTorch and TripoSR are already installed.
)
echo.
echo Downloading the model ^(about 1.7 GB, once^) and testing it...
python -c "import worker; worker.model(); print('TripoSR is ready.')" || (echo. & echo TripoSR couldn't be loaded: see the message above, and send it to the studio's support chat. & pause & exit /b 1)
echo.
echo Done. Close this window and run start.bat in the voice-server folder again.
pause
