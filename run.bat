@echo off
rem PUR v2: start. Restarts by itself after a crash. Close the window or press Ctrl+C to stop.
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONUTF8=1
if not exist .venv\Scripts\python.exe (
  echo Run setup.bat first.
  pause
  exit /b 1
)
:loop
.venv\Scripts\python.exe run.py
set EC=%ERRORLEVEL%
if %EC% EQU 0 exit /b 0
if %EC% EQU 2 (
  echo.
  echo Configuration error in .env. Fix it and run run.bat again.
  pause
  exit /b 2
)
echo.
echo PUR stopped (exit %EC%). Restart in 15 s (close the window to quit). Log: logs\pur.log
timeout /t 15 >nul
goto loop
