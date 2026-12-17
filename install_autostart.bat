@echo off
setlocal
set "ROOT=%~dp0"
if exist "%ROOT%.venv\Scripts\python.exe" (
  "%ROOT%.venv\Scripts\python.exe" "%ROOT%scripts\install_autostart.py"
) else (
  python "%ROOT%scripts\install_autostart.py"
)
endlocal
