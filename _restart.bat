taskkill /F /PID 10960 2>nul || true
powershell -Command "Start-Process 'C:\Users\Putri\AppData\Local\hermes-new\tools\python-3.14.9+20261021-win32-x64\python.exe' -ArgumentList 'app.py' -WorkingDirectory 'C:\Users\Putri\AI OS\agent-work\webapp' -WindowStyle Hidden"
