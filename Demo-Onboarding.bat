@echo off
setlocal
cd /d "%~dp0"
set "demo_python="
if exist ".venv\Scripts\python.exe" set "demo_python=.venv\Scripts\python.exe"
if not defined demo_python for %%P in (python.exe) do set "demo_python=%%~$PATH:P"
if not defined demo_python for /d %%D in ("%LocalAppData%\Programs\Python\Python3*") do if exist "%%~D\python.exe" set "demo_python=%%~D\python.exe"
if not defined demo_python for %%P in (py.exe) do set "demo_python=%%~$PATH:P"
if not defined demo_python (
  echo Install Python 3.11 or later, then run this file again.
  pause
  exit /b 1
)
"%demo_python%" -c "import flask, waitress, requests, cryptography" >nul 2>nul
if errorlevel 1 (
  "%demo_python%" -m pip install -r requirements.txt
  if errorlevel 1 goto failed
)
"%demo_python%" -u -m seekarr.onboarding_demo
if errorlevel 1 goto failed
exit /b 0
:failed
echo The onboarding demo could not run. See the error above.
pause
exit /b 1
