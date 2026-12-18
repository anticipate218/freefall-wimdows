@echo off
setlocal EnableExtensions DisableDelayedExpansion
pushd "%~dp0" || exit /b 1
if exist "runtime\pythonw.exe" (
    set "PYBIN=%CD%\runtime"
    set "TCL_LIBRARY=%CD%\runtime\tcl\tcl8.6"
    set "TK_LIBRARY=%CD%\runtime\tcl\tk8.6"
) else (
    set "PYBIN=%CD%\.venv\Scripts"
)
if /i "%~1"=="--check" goto check
set "APP=freefall.win_float"
if /i "%~1"=="--panel" set "APP=freefall.win_panel"
if /i "%~1"=="--debug" goto debug
if not exist "%PYBIN%\pythonw.exe" goto missing
start "" "%PYBIN%\pythonw.exe" -I -B -X utf8 -m %APP%
goto done
:check
if not exist "runtime\verify.py" goto localcheck
"%PYBIN%\python.exe" -I -B -X utf8 runtime\verify.py --verify
goto done
:localcheck
if not exist "%PYBIN%\python.exe" goto missing
"%PYBIN%\python.exe" -I -B -X utf8 scripts\setup_windows.py --check
goto done
:debug
"%PYBIN%\python.exe" -I -B -X utf8 -m %APP%
goto done
:missing
echo Freefall runtime missing. Run Install.cmd or restore the complete portable folder.
popd
exit /b 1
:done
set "RESULT=%ERRORLEVEL%"
popd
exit /b %RESULT%
