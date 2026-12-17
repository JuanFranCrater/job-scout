@echo off
cd /d %~dp0
set PYTHONIOENCODING=utf-8
rem Logs each run to run.log (previous run kept as run.prev.log)
if exist run.log move /y run.log run.prev.log >nul
powershell -NoProfile -Command "& { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8; $OutputEncoding = [System.Text.Encoding]::UTF8; if (Test-Path '.venv\Scripts\python.exe') { $py = '.venv\Scripts\python.exe' } elseif (Get-Command py -ErrorAction SilentlyContinue) { $py = 'py' } else { $py = 'python' }; & $py -u job_scout.py 2>&1 | ForEach-Object { Write-Host $_; $_ } | Out-File -FilePath run.log -Encoding utf8; if ($LASTEXITCODE -eq 0) { & $py -u apply_fit.py 2>&1 | ForEach-Object { Write-Host $_; $_ } | Out-File -FilePath run.log -Encoding utf8 -Append } else { Write-Host '[run.bat] job_scout.py failed - see run.log. Skipping apply_fit.py.' } }"
start "" "%~dp0index.html"
if "%1"=="nopause" exit /b
pause
