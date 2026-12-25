@echo off
"%~dp0runtime\python.exe" -B "%~dp0vk_video.py" %*
exit /b %errorlevel%
