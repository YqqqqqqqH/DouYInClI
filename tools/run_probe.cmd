@echo off
rem Daily runner for dy_probe, meant for Windows Task Scheduler.
rem Runs from the repo root, appends output to out\probe\run.log and,
rem when capabilities changed (exit code 3), opens out\probe\latest.md.
rem Set DY_PYTHON to use a specific interpreter (default: python on PATH).
setlocal
cd /d "%~dp0.."
if not exist out\probe mkdir out\probe
if "%DY_PYTHON%"=="" set "DY_PYTHON=python"
set "PYTHONIOENCODING=utf-8"
echo ==== %DATE% %TIME% >> out\probe\run.log
"%DY_PYTHON%" tools\dy_probe.py >> out\probe\run.log 2>&1
set "rc=%ERRORLEVEL%"
echo exit=%rc% >> out\probe\run.log
if "%rc%"=="3" start "" "out\probe\latest.md"
exit /b %rc%
