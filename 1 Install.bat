@echo off
setlocal
cd /d "%~dp0"
set "PY="
call :find
if defined PY goto install

echo A Python version that works with this app wasn't found.
echo It needs 64-bit Python 3.11, 3.12, 3.13, or 3.14. Newer versions don't work yet.
echo.
echo What this computer has:
py --list 2>nul
where python 2>nul
echo.
choice /c YN /m "Install Python 3.13 now, next to any other version that you have"
if errorlevel 2 goto fail
winget install -e --id Python.Python.3.13 --scope user --accept-package-agreements --accept-source-agreements
call :find
if defined PY goto install
echo.
echo Python 3.13 still wasn't found. Close this window and run this file again.
echo If that doesn't help, install "Windows installer (64-bit)" for Python 3.13 from:
echo https://www.python.org/downloads/windows/
goto fail

:install
echo Using %PY%
echo This downloads several GB, so it can take a while.
set "VPY=.venv\Scripts\python.exe"
if exist "%VPY%" goto packages
%PY% -m venv .venv
if errorlevel 1 goto fail
:packages
"%VPY%" -m pip install --upgrade pip || goto fail
"%VPY%" -m pip install torch torchvision --index-url https://download.pytorch.org/whl/cu126 || goto fail
"%VPY%" -m pip install -e . || goto fail
"%VPY%" -m footage setup || goto fail
"%VPY%" -c "import torch; print('Graphics card:', torch.cuda.get_device_name(0) if torch.cuda.is_available() else 'NOT FOUND. The app will work, but slowly. Update your NVIDIA driver.')"
echo.
echo Installed. Next, open "3 Start.bat", and then select Setup to add your photos.
pause
exit /b 0

:fail
echo.
echo Installation stopped. Copy the messages above to get help.
pause
exit /b 1

:find
for %%V in (3.13 3.12 3.14 3.11) do call :try py -%%V
for %%V in (313 312 314 311) do call :try "%LocalAppData%\Programs\Python\Python%%V\python.exe"
for %%V in (313 312 314 311) do call :try "%ProgramFiles%\Python%%V\python.exe"
for %%V in (3.13 3.12 3.14 3.11) do call :try python%%V
call :try python
call :try python3
exit /b 0

:try
if defined PY exit /b 0
%* -c "import sys; sys.exit(not ((3,11) <= sys.version_info[:2] <= (3,14) and sys.maxsize > 2**32))" >nul 2>&1
if not errorlevel 1 set "PY=%*"
exit /b 0
