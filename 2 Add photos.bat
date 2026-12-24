@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Run "1 Install.bat" first.
  pause
  exit /b 1
)
set "P=%~1"
if not defined P (
  echo To add a folder, drag it onto this file, or paste its path here.
  echo To check the folders that you already added for new files, press Enter.
  set /p "P=Folder: "
)
if defined P set "P=%P:"=%"
if not defined P (
  ".venv\Scripts\python.exe" -m footage index
) else (
  call :add
)
echo.
echo To see your photos, open "3 Start.bat".
pause
exit /b 0
:add
if "%P:~-1%"=="\" set "P=%P%."
".venv\Scripts\python.exe" -m footage index "%P%"
exit /b
