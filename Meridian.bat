@echo off
rem MERIDIAN (WSI Resources). No argument: the desktop app. Anything else is passed to
rem the command line, e.g.:
rem   Meridian.bat ptv3 check      is PTV3's database free right now?
rem   Meridian.bat ptv3 sync       add PTV3 rows Meridian lacks
rem   Meridian.bat lake publish    re-publish the agent lake
rem   Meridian.bat mcp             the MCP server (for Claude)
rem   Meridian.bat shortcut        Start-menu shortcut (add --desktop for one there too)
rem   Meridian.bat collector status   the background collector
setlocal
cd /d "%~dp0"
set "VENV=%USERPROFILE%\.finalterminal\venv\Scripts"
if not exist "%VENV%\python.exe" (
    echo.
    echo   Meridian's Python environment is missing. Build it with:
    echo     py -3.14 -m venv "%USERPROFILE%\.finalterminal\venv"
    echo     "%VENV%\python.exe" -m pip install -r requirements.txt
    echo.
    pause
    exit /b 1
)
if /i "%~1"=="shortcut" (
    if /i "%~2"=="--desktop" (
        powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0tools\Install-Shortcut.ps1" -PythonW "%VENV%\pythonw.exe" -Project "%~dp0." -Desktop
    ) else (
        powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0tools\Install-Shortcut.ps1" -PythonW "%VENV%\pythonw.exe" -Project "%~dp0."
    )
    exit /b %errorlevel%
)
if "%~1"=="" (
    start "" "%VENV%\pythonw.exe" -m finalterminal gui
    exit /b 0
)
"%VENV%\python.exe" -m finalterminal %*
if errorlevel 1 pause
endlocal
