@echo off
rem PUR Minecraft: автономный запуск игрового тела (без основного ядра или в дополнение к нему).
chcp 65001 >nul
cd /d "%~dp0minecraft"
where node >nul 2>nul
if errorlevel 1 (
  echo Node.js 18+ not found in PATH. Install from https://nodejs.org/
  pause
  exit /b 1
)
if not exist node_modules (
  echo Installing Node dependencies...
  call npm install
)
:loop
node src\index.js
set EC=%ERRORLEVEL%
if %EC% EQU 0 exit /b 0
if %EC% EQU 2 (
  echo.
  echo Configuration error: set OWNER_MC in ..\.env or owner in minecraft\config.json.
  pause
  exit /b 2
)
echo.
echo Minecraft bot stopped (exit %EC%). Restart in 5 s (close the window to quit). Log: minecraft\logs\bot.log
timeout /t 5 >nul
goto loop
