@echo off
REM HRP helper: speaks voice-overs in your cloned voice (NVIDIA GPU) and runs Academy lesson code on this computer.
REM First run: creates a Python environment and installs everything (about 5 GB with the model). Needs Python 3.11.
cd /d "%~dp0"
if not exist .venv (
  echo Creating the Python environment...
  py -3.11 -m venv .venv || (echo Python 3.11 is needed: https://www.python.org/downloads/release/python-3119/ & pause & exit /b 1)
  call .venv\Scripts\activate.bat
  python -m pip install --upgrade pip
  echo Installing PyTorch with CUDA...
  pip install torch==2.6.0 torchaudio==2.6.0 --index-url https://download.pytorch.org/whl/cu124 || (pause & exit /b 1)
  pip install -r requirements.txt || (pause & exit /b 1)
) else (
  call .venv\Scripts\activate.bat
  echo Checking for updates to the helper's packages...
  pip install -q -r requirements.txt
)
if exist indicf5\.venv (
  echo Starting IndicF5 ^(Hindi^) in its own window...
  start "IndicF5 helper" /min cmd /c indicf5\start.bat
)
if exist sf3d\.venv (
  echo Starting Stable Fast 3D in its own window...
  start "Stable Fast 3D helper" /min cmd /c sf3d\start.bat
)
if exist hunyuan3d\.venv (
  echo Starting Hunyuan3D in its own window...
  start "Hunyuan3D helper" /min cmd /c hunyuan3d\start.bat
)
if exist tripo3d\.venv (
  echo Starting TripoSR ^(3D models^) in its own window...
  start "TripoSR helper" /min cmd /c tripo3d\start.bat
)
python server.py
pause
