@echo off
setlocal
set "PYTHONUTF8=1"

REM Stop any previously running OpenDive instance cleanly
powershell -NoProfile -WindowStyle Hidden -Command "Get-CimInstance Win32_Process | Where-Object { $_.Name -like 'python*' -and $_.CommandLine -like '*opendive_app.py*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }" >nul 2>&1

REM Reads OPENDIVE_SERVER and OPENDIVE_TOKEN automatically from ..\.env or CLI args (`--server ... --token ...`)
where pythonw >nul 2>&1
if %ERRORLEVEL%==0 (
    start "" pythonw "%~dp0opendive_app.py" %*
) else (
    start "" python "%~dp0opendive_app.py" %*
)
