@echo off
setlocal
wsl.exe -d openEuler --cd "%~dp0." --exec python3 -B -m oeagent chat
if errorlevel 1 pause
