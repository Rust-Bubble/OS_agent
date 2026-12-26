@echo off
setlocal
rem Resolve the repository from this script, not the caller's working directory.
wsl.exe -d openEuler --cd "%~dp0." --exec python3 -B -m oeagent chat
if errorlevel 1 pause
