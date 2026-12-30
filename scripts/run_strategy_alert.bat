@echo off
setlocal
cd /d "%~dp0.."

set "PY_EXE="
if exist "venv\Scripts\python.exe" set "PY_EXE=%CD%\venv\Scripts\python.exe"
if not defined PY_EXE if exist ".venv\Scripts\python.exe" set "PY_EXE=%CD%\.venv\Scripts\python.exe"
if not defined PY_EXE set "PY_EXE=python"

"%PY_EXE%" "%CD%\scripts\scheduled_strategy_alert.py" %*
exit /b %ERRORLEVEL%
