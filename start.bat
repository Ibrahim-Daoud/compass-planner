@echo off
rem Start Compass with a visible console (useful if something goes wrong).
rem Close this window or press Ctrl+C to stop the server.
cd /d "%~dp0"
python compass_main.py %*
pause
