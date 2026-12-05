@echo off
rem PUR v2: first-time setup on Windows. Run once, and again after updates.
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONUTF8=1
set PY=
where py >nul 2>nul && set PY=py -3
if not defined PY where python >nul 2>nul && set PY=python
if not defined PY (
  echo Python not found. Install Python 3.12+ from python.org and tick "Add python.exe to PATH".
  pause
  exit /b 1
)
%PY% --version
if not exist .venv\Scripts\python.exe %PY% -m venv .venv
.venv\Scripts\python.exe -m pip install --upgrade pip -q
.venv\Scripts\python.exe -m pip install -r requirements.txt -q
if errorlevel 1 (
  echo pip install failed, see above.
  pause
  exit /b 1
)
if not exist .env copy .env.example .env >nul
if not exist tools\cloudflared.exe (
  echo Downloading cloudflared for the Telegram panel...
  curl -L --fail --proto "=https" --tlsv1.2 -s -o tools\cloudflared.exe https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe
  if errorlevel 1 echo Could not download cloudflared - the panel will open only on this PC. Download it manually into tools\cloudflared.exe
)
if not exist tools\stockfish.exe (
  echo Downloading Stockfish for chess...
  curl -L --fail --proto "=https" --tlsv1.2 -s -o tools\sf.zip https://github.com/official-stockfish/Stockfish/releases/latest/download/stockfish-windows-x86-64-universal.zip
  if errorlevel 1 (
    echo Could not download Stockfish - chess stays off. Put stockfish.exe into tools\ manually.
  ) else (
    mkdir tools\sf_tmp 2>nul
    tar -xf tools\sf.zip -C tools\sf_tmp
    for /r tools\sf_tmp %%f in (stockfish*.exe) do copy /y "%%f" tools\stockfish.exe >nul
    rmdir /s /q tools\sf_tmp
    del tools\sf.zip
  )
)
if not exist tools\ffmpeg.exe (
  echo Downloading ffmpeg for video and voice notes, about 150 MB...
  curl -L --fail --proto "=https" --tlsv1.2 -s -o tools\ff.zip https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip
  if errorlevel 1 (
    echo Could not download ffmpeg - videos will show only a preview. Put ffmpeg.exe into tools\ manually.
  ) else (
    mkdir tools\ff_tmp 2>nul
    tar -xf tools\ff.zip -C tools\ff_tmp
    for /r tools\ff_tmp %%f in (ffmpeg*.exe) do copy /y "%%f" tools\ffmpeg.exe >nul
    rmdir /s /q tools\ff_tmp
    del tools\ff.zip
  )
)
if not exist data\pur01.db if exist data\import\pur01_v1.db (
  echo Importing Pur 01 memory from v1...
  .venv\Scripts\python.exe tools\import_v1.py data\import\pur01_v1.db
)
where node >nul 2>nul
if errorlevel 1 (
  echo Node.js not found - Minecraft client will stay off until Node 18+ is installed.
) else (
  node --version
  if not exist minecraft\config.json if exist minecraft\config.example.json copy minecraft\config.example.json minecraft\config.json >nul
  if not exist minecraft\node_modules (
    echo Installing Minecraft client dependencies...
    pushd minecraft
    call npm install
    popd
  )
)
echo.
echo Self-check:
set FAIL=0
.venv\Scripts\python.exe tests\test_core.py || set FAIL=1
.venv\Scripts\python.exe tests\test_life.py || set FAIL=1
.venv\Scripts\python.exe tests\test_initiative.py || set FAIL=1
.venv\Scripts\python.exe tests\test_memory.py || set FAIL=1
.venv\Scripts\python.exe tests\test_repeats.py || set FAIL=1
.venv\Scripts\python.exe tests\test_senses.py || set FAIL=1
.venv\Scripts\python.exe tests\test_chess.py || set FAIL=1
.venv\Scripts\python.exe tests\test_scenarios.py || set FAIL=1
.venv\Scripts\python.exe tests\test_week.py || set FAIL=1
.venv\Scripts\python.exe tests\test_platforms.py || set FAIL=1
.venv\Scripts\python.exe tests\test_panel.py || set FAIL=1
.venv\Scripts\python.exe tests\test_startup.py || set FAIL=1
.venv\Scripts\python.exe tests\test_minecraft.py || set FAIL=1
.venv\Scripts\python.exe tests\test_tricky.py || set FAIL=1
where node >nul 2>nul
if not errorlevel 1 if exist minecraft\node_modules (
  call npm --prefix minecraft test || set FAIL=1
)
echo.
if %FAIL% NEQ 0 (
  echo Self-check FAILED! Check output above.
  pause
  exit /b 1
)
echo Done. Check .env, then start with run.bat
pause
