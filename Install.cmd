@echo off
setlocal EnableExtensions DisableDelayedExpansion
pushd "%~dp0" || exit /b 1
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -I -B -X utf8 scripts\setup_windows.py %*
) else (
    py -3.13 -I -B -X utf8 scripts\setup_windows.py %*
)
set "RESULT=%ERRORLEVEL%"
popd
if not "%RESULT%"=="0" (
    echo Install 64-bit Python 3.13 with the Python launcher and Tcl/Tk. See README.md.
    if "%~1"=="" pause
) else (
    echo Ready. Double-click Freefall.cmd to start.
)
exit /b %RESULT%
