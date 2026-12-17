@echo off
cd /d "%~dp0"
setlocal
echo Starting AI Mobile Hub on http://0.0.0.0:8787 ...
"%~dp0.venv\Scripts\python.exe" -m uvicorn server:app --host 0.0.0.0 --port 8787
endlocal
