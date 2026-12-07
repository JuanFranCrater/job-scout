@echo off
cd /d %~dp0
set PYTHONIOENCODING=utf-8
rem Logs each run to run.log (previous run kept as run.prev.log)
if exist run.log move /y run.log run.prev.log >nul
powershell -NoProfile -Command "& { if (Test-Path '.venv\Scripts\python.exe') { $py = '.venv\Scripts\python.exe' } elseif (Get-Command py -ErrorAction SilentlyContinue) { $py = 'py' } else { $py = 'python' }; & $py -u job_scout.py 2>&1 | Tee-Object -FilePath run.log; & $py -u apply_fit.py 2>&1 | Tee-Object -FilePath run.log -Append }"
start "" "%~dp0index.html"
if "%1"=="nopause" exit /b
pause
