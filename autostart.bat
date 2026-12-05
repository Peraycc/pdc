@echo off
rem PUR v2: start automatically when you log in to Windows (Task Scheduler). "autostart.bat off" removes it.
cd /d "%~dp0"
if /i "%1"=="off" (
  schtasks /delete /tn "PUR v2" /f
  pause
  exit /b
)
schtasks /create /tn "PUR v2" /tr "\"%~dp0run.bat\"" /sc onlogon /rl limited /f
pause
