@echo off
setlocal
if not defined VK_PYTHON set "VK_PYTHON=python"
set "ENV_DIR=%~dp0.venv-win"
set "RUNNER=%ENV_DIR%\Scripts\python.exe"
if exist "%RUNNER%" goto dependencies
"%VK_PYTHON%" -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)"
if errorlevel 1 (
  echo Python 3.11+ required. Set VK_PYTHON to the path to python.exe.
  exit /b 1
)
"%VK_PYTHON%" -m venv "%ENV_DIR%" || exit /b 1
:dependencies
"%RUNNER%" -c "from importlib.metadata import version; assert version('yt-dlp')=='2026.12.12' and version('truststore')=='0.10.5'" >nul 2>&1
if not errorlevel 1 goto launch
"%RUNNER%" -m pip install --only-binary=:all: yt-dlp==2026.12.12 truststore==0.10.5 || exit /b 1
:launch
"%RUNNER%" "%~dp0vk_video.py" %*
exit /b %errorlevel%
