@echo off
rem Ancestry Map - start the local app and open it in your browser (Windows).
rem Needs Python 3.9+ from https://www.python.org/downloads/ (no pip installs). Close this window to stop.
cd /d "%~dp0"
where py >nul 2>nul
if %ERRORLEVEL%==0 (
  py -3 scripts\serve_map.py --open %*
) else (
  python scripts\serve_map.py --open %*
)
if errorlevel 1 pause
