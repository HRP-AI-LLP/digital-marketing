@echo off
REM HRP custom voice server: speaks voice-overs in your cloned voice on this computer's NVIDIA GPU.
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
)
python server.py
pause
