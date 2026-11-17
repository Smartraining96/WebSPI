@echo off
REM SmartAI Webapp - One-click restart
REM Usage: double-click this file or run from cmd

title SmartAI Webapp Restart
cd /d "C:\Users\Putri\AI OS\agent-work\webapp"

echo Killing existing python.exe on port 8765...
for /f "tokens=5" %%a in ('netstat -ano ^| findstr :8765') do (
    taskkill /F /PID %%a 2>nul
)

echo Starting webapp with hermes-new python 3.14.9...
start "" "C:\Users\Putri\AppData\Local\hermes-new\tools\python-3.14.9+20261021-win32-x64\python.exe" app.py

echo.
echo Webapp starting on http://127.0.0.1:8765
echo Login: ADMIN / 1
echo.
timeout /t 3 >nul

echo Verifying /login endpoint...
curl -s -o nul -w "HTTP %{http_code}\n" http://127.0.0.1:8765/login 2>nul || echo "curl not in PATH - open http://127.0.0.1:8765/login in browser"

echo.
echo Done. Press any key to close.
pause >nul