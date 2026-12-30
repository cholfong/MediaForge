@echo off
chcp 65001 >nul
setlocal EnableExtensions
cd /d "%~dp0"
set "APP_DIR=%~dp0app"
set "PY=%APP_DIR%\python\python.exe"
set "CLI=%APP_DIR%\converter_cli.py"
if not exist "%PY%" goto missing
if not exist "%CLI%" goto missing
set "PYTHONHOME="
set "PYTHONPATH="
set "PYTHONNOUSERSITE=1"
set "PYTHONUTF8=1"
if "%~1"=="" goto usage
"%PY%" -B "%CLI%" %*
set "EC=%ERRORLEVEL%"
echo.
echo Exit code: %EC%
pause
exit /b %EC%

:usage
"%PY%" -B "%CLI%" --drag-help
pause
exit /b 0

:missing
echo Required program files were not found: app\python\python.exe or app\converter_cli.py
echo Keep the full folder structure: launchers on top level, app on second level.
pause
exit /b 1
