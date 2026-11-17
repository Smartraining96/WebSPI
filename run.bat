@echo off
cd /d "%~dp0"
set "PYTHON_EXE=C:\Users\Putri\AppData\Local\hermes-new\tools\python-3.14.9+20261021-win32-x64\python.exe"
if not exist "%PYTHON_EXE%" (
    set "PYTHON_EXE=C:\Users\Putri\AppData\Local\hermes-new\tools\python-3.14.7+20260901-win32-x64\python.exe"
)
echo Starting Flask webapp with Hermes Python...
"%PYTHON_EXE%" app.py
pause
