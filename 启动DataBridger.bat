@echo off
setlocal EnableExtensions
chcp 65001 >nul
cd /d "%~dp0"

if not exist ".venv\Scripts\pythonw.exe" (
    call "首次安装依赖.bat"
    if not exist ".venv\Scripts\pythonw.exe" exit /b 1
)

start "" /D "%~dp0" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0app.py"
exit /b 0