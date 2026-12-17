@echo off
setlocal
set "TARGET=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\ai-mobile-hub-autostart.bat"
if exist "%TARGET%" (
  del /f /q "%TARGET%"
  echo Removed autostart: %TARGET%
) else (
  echo Autostart script not found.
)
endlocal
