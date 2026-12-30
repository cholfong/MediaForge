@echo off
chcp 65001 >nul
setlocal EnableExtensions
cd /d "%~dp0"
set "APP_DIR=%~dp0app"
set "PYW=%APP_DIR%\python\pythonw.exe"
set "GUI=%APP_DIR%\converter_gui.py"
set "BROKER=%APP_DIR%\open_in_explorer_broker.ps1"
set "WINDOWS_POWERSHELL=%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe"
if not exist "%PYW%" goto missing
if not exist "%GUI%" goto missing
if not exist "%BROKER%" goto missing
if not exist "%WINDOWS_POWERSHELL%" goto missing
set "PYTHONHOME="
set "PYTHONPATH="
set "PYTHONNOUSERSITE=1"
set "PYTHONUTF8=1"
start "" "%WINDOWS_POWERSHELL%" -NoProfile -NonInteractive -STA -WindowStyle Hidden -ExecutionPolicy Bypass -File "%BROKER%"
start "" "%PYW%" -B "%GUI%"
exit /b 0
:missing
echo Required program files were not found: app\python\pythonw.exe, app\converter_gui.py or app\open_in_explorer_broker.ps1
echo Keep the full folder structure: launchers on top level, app on second level.
pause
exit /b 1
