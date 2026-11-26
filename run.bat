@echo off
title AI Company (keep this window open)
cd /d "%~dp0"

rem Already running? Just open the dashboard.
netstat -ano | findstr /r /c:":8080 .*LISTENING" >nul
if %errorlevel%==0 (
  start "" http://localhost:8080
  exit /b 0
)

if not exist .venv (
  echo First-time setup, this takes a minute...
  python -m venv .venv
  .venv\Scripts\python -m pip install -r requirements.txt
)

echo.
echo  AI Company is starting. Your browser will open http://localhost:8080
echo  Keep this window open while you use it. Close it to stop.
echo.
rem Open the browser a few seconds after the server starts.
start "" /min cmd /c "timeout /t 4 /nobreak >nul & start "" http://localhost:8080"
.venv\Scripts\python -m uvicorn app.main:app --host 127.0.0.1 --port 8080
