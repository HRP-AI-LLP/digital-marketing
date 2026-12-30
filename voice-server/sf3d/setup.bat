@echo off
REM One-time set-up of Stable Fast 3D (Stability AI Community Licence). See README.md in this folder.
cd /d "%~dp0"
where git >nul 2>nul || (echo Git is needed first: https://git-scm.com/download/win & pause & exit /b 1)
REM Visual Studio C++ tools (to compile two small parts of Stable Fast 3D)
set "VSWHERE=%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe"
if not exist "%VSWHERE%" (echo Visual Studio Build Tools are needed first: see README.md, step 1. & pause & exit /b 1)
REM CUDA 12.4 officially supports Visual Studio 2017-2022, so VS 2022 is used when it is installed.
for /f "usebackq tokens=*" %%i in (`"%VSWHERE%" -version [17.0^,18.0^) -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath`) do set "VSPATH=%%i"
if not defined VSPATH (
  REM Only a newer Visual Studio, 2026 or version 18, is installed: let CUDA 12.4 use it anyway.
  for /f "usebackq tokens=*" %%i in (`"%VSWHERE%" -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath`) do set "VSPATH=%%i"
  set "NVCC_APPEND_FLAGS=-allow-unsupported-compiler -D_ALLOW_COMPILER_AND_STL_VERSION_MISMATCH"
  set "CL=/D_ALLOW_COMPILER_AND_STL_VERSION_MISMATCH"
)
if not defined VSPATH (echo Visual Studio is installed but without "Desktop development with C++": see README.md, step 1. & pause & exit /b 1)
echo Using the C++ compiler from: %VSPATH%
call "%VSPATH%\VC\Auxiliary\Build\vcvars64.bat" >nul
where nvcc >nul 2>nul || (echo The NVIDIA CUDA Toolkit 12.4 is needed: see README.md, step 2. & pause & exit /b 1)
set DISTUTILS_USE_SDK=1
if not exist stable-fast-3d (
  echo Downloading Stable Fast 3D...
  git clone --depth 1 https://github.com/Stability-AI/stable-fast-3d.git || (pause & exit /b 1)
)
if not exist .venv (
  py -3.11 -m venv .venv 2>nul || py -3.10 -m venv .venv || (echo Python 3.10 or 3.11 is needed. & pause & exit /b 1)
)
call .venv\Scripts\activate.bat
if not exist .venv\installed.txt (
  python -m pip install --upgrade pip
  pip install -U setuptools==69.5.1 wheel
  echo Installing PyTorch with CUDA...
  pip install torch==2.6.0 torchvision==0.21.0 --index-url https://download.pytorch.org/whl/cu124 || (pause & exit /b 1)
  echo Installing Stable Fast 3D ^(compiles two small parts: a few minutes^)...
  pushd stable-fast-3d
  REM The two parts it compiles need PyTorch while they build, so they are built against this venv's PyTorch
  REM (--no-build-isolation); everything else installs normally.
  findstr /v /i "texture_baker uv_unwrapper" requirements.txt > ..\requirements-rest.txt
  pip install -r ..\requirements-rest.txt || (popd & pause & exit /b 1)
  pip install --no-build-isolation ./texture_baker/ ./uv_unwrapper/ || (popd & pause & exit /b 1)
  popd
  pip install fastapi uvicorn "huggingface_hub[cli]" || (pause & exit /b 1)
  echo done> .venv\installed.txt
) else (
  echo PyTorch and Stable Fast 3D are already installed.
)
echo.
echo Signing in to Hugging Face (Stable Fast 3D needs it: accept its licence on huggingface.co first).
hf auth whoami >nul 2>nul && (echo Already signed in to Hugging Face.) || (hf auth login || huggingface-cli login || (echo Sign-in failed. & pause & exit /b 1))
echo.
echo Downloading the model and testing it...
python -c "import worker; worker.model(); print('Stable Fast 3D is ready.')" || (echo. & echo Stable Fast 3D couldn't be loaded: see the message above. If it says gated or 401, accept the licence at https://huggingface.co/stabilityai/stable-fast-3d with the same Hugging Face account. & pause & exit /b 1)
echo.
echo Done. Close this window and run start.bat in the voice-server folder again.
pause
