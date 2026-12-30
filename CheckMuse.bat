@echo off
setlocal
cd /d "%~dp0" || exit /b 1
if exist ".venv\Scripts\python.exe" set "PATH=%CD%\.venv\Scripts;%PATH%"
python check_muse.py
if errorlevel 1 goto finish
echo Pause other Muse tasks and record regular and bonus balances first. One generated image will be sent to Muse.
echo No desktop screenshot or desktop action. This may use quota.
choice /C YN /M "Run live test"
if errorlevel 2 goto finish
if errorlevel 1 python check_muse.py --live
:finish
pause
