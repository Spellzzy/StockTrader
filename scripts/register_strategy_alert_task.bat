@echo off
setlocal
set "TASK_NAME=StockAI_StrategyAlert"
set "VBS=%~dp0run_hidden.vbs"
set "SCRIPT=%~dp0scheduled_strategy_alert.py"

schtasks /create /tn "%TASK_NAME%" /tr "wscript.exe //nologo \"%VBS%\" \"%SCRIPT%\"" /sc daily /st 09:00 /f
if errorlevel 1 (
  echo Register failed. Try running this file as Administrator.
) else (
  echo Register OK (hidden background mode, no console popup).
  schtasks /query /tn "%TASK_NAME%"
)
pause
