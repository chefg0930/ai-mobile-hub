@echo off
setlocal
set "URL=http://127.0.0.1:8787"
set "EDGE1=%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"
set "EDGE2=%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"
set "CHROME1=%ProgramFiles%\Google\Chrome\Application\chrome.exe"
set "CHROME2=%LocalAppData%\Google\Chrome\Application\chrome.exe"

if exist "%EDGE1%" (
  start "" "%EDGE1%" --app=%URL%
  goto :eof
)
if exist "%EDGE2%" (
  start "" "%EDGE2%" --app=%URL%
  goto :eof
)
if exist "%CHROME1%" (
  start "" "%CHROME1%" --app=%URL%
  goto :eof
)
if exist "%CHROME2%" (
  start "" "%CHROME2%" --app=%URL%
  goto :eof
)
start "" "%URL%"
endlocal
