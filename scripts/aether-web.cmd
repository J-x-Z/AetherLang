@echo off
setlocal
if not defined AETHER_WEB_PYTHON set "AETHER_WEB_PYTHON=python.exe"
"%AETHER_WEB_PYTHON%" -B "%~dp0scripts\aether-web.py" %*
exit /b %errorlevel%
