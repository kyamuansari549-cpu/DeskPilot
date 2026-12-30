@echo off
setlocal
cd /d "%~dp0" || exit /b 1
echo Preparing local DeskPilot environment...
if exist ".venv\Scripts\python.exe" goto install
python -m venv .venv || goto failed
:install
".venv\Scripts\python.exe" -m pip install -q -r requirements.txt || goto failed
if not exist ".env" echo PROVIDER=muse>.env
if /i "%~1"=="--local" exit /b 0
echo Checking Windows and WSL. No Muse request will be sent.
".venv\Scripts\python.exe" check_muse.py
pause
exit /b
:failed
echo Setup failed. Check the error above. Python 3.11 with Tk is recommended.
if /i "%~1"=="--local" exit /b 1
pause
exit /b 1
