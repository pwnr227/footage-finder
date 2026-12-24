@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Run "1 Install.bat" first.
  pause
  exit /b 1
)
echo Footage Finder opens in your browser in a few seconds. To stop it, close this window.
start "" /min cmd /c "timeout /t 8 /nobreak >nul & start http://localhost:8420"
".venv\Scripts\python.exe" -m footage serve
pause
