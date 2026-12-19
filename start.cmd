@echo off
setlocal
where uv >nul 2>&1
if errorlevel 1 (
  echo Install uv and add it to PATH.
  exit /b 1
)
uv run "%~dp0vk_video.py" %*
exit /b %errorlevel%
