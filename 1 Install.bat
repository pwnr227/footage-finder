@echo off
setlocal
cd /d "%~dp0"
set "PY="
for %%V in (3.13 3.12 3.14 3.11) do if not defined PY (py -%%V -c "import struct,sys; sys.exit(struct.calcsize('P') != 8)" >nul 2>&1 && set "PY=py -%%V")
if not defined PY (
  echo 64-bit Python 3.11 to 3.14 wasn't found.
  echo Install Python 3.13 from https://www.python.org/downloads/windows/ and then run this file again.
  goto fail
)
echo Using %PY%. This downloads several GB, so it can take a while.
if not exist ".venv\Scripts\python.exe" (%PY% -m venv .venv || goto fail)
set "VPY=.venv\Scripts\python.exe"
"%VPY%" -m pip install --upgrade pip || goto fail
"%VPY%" -m pip install torch torchvision --index-url https://download.pytorch.org/whl/cu126 || goto fail
"%VPY%" -m pip install -e . || goto fail
"%VPY%" -m footage setup || goto fail
"%VPY%" -c "import torch; print('Graphics card:', torch.cuda.get_device_name(0) if torch.cuda.is_available() else 'NOT FOUND. The app will work, but slowly. Update your NVIDIA driver.')"
echo.
echo Installed. Next, drag a small photo folder onto "2 Add photos.bat".
pause
exit /b 0
:fail
echo.
echo Installation stopped. Copy the messages above to get help.
pause
exit /b 1
