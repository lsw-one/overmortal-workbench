@echo off
setlocal
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "LIQUID_GLASS_QT_API=pyside6"
set "DAILY_PYTHONW=D:\conda\envs\game_tool\pythonw.exe"
if not exist "%DAILY_PYTHONW%" (
    echo Daily cannot find the game_tool pythonw.exe.
    echo Expected: D:\conda\envs\game_tool\pythonw.exe
    echo Check the environment or edit DAILY_PYTHONW at the top of run.bat.
    pause
    exit /b 1
)
set "DAILY_PROTO=%~dp0proto2.py"
if not exist "%DAILY_PROTO%" (
    echo Daily cannot find proto2.py.
    pause
    exit /b 1
)
start "" "%DAILY_PYTHONW%" "%DAILY_PROTO%" %*
if errorlevel 1 (
    echo Daily failed to start pythonw.exe.
    pause
    exit /b 1
)
exit /b 0
