@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul
cd /d "%~dp0"
title Data Bridger - 安装运行依赖

set "PYEXE="
set "PYARGS="

where py >nul 2>nul
if not errorlevel 1 (
    set "PYEXE=py"
    set "PYARGS=-3"
    !PYEXE! !PYARGS! -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
    if errorlevel 1 (
        set "PYEXE="
        set "PYARGS="
    )
)

if not defined PYEXE (
    where python >nul 2>nul
    if not errorlevel 1 (
        set "PYEXE=python"
        python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
        if errorlevel 1 set "PYEXE="
    )
)

if not defined PYEXE (
    echo.
    echo 未找到 Python 3.10 或更高版本。
    echo 请先安装 Python：https://www.python.org/downloads/windows/
    echo 安装时请勾选 Add python.exe to PATH，然后重新双击本文件。
    echo.
    pause
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    echo 正在创建独立运行环境 .venv ...
    %PYEXE% %PYARGS% -m venv .venv
    if errorlevel 1 goto :failed
)

".venv\Scripts\python.exe" -c "import PySide6, psutil" >nul 2>nul
if not errorlevel 1 (
    echo.
    echo 运行依赖已安装，无需重复操作。
    echo 以后双击 启动DataBridger.vbs 即可打开程序。
    echo.
    pause
    exit /b 0
)

echo 正在安装依赖，请保持网络连接 ...
".venv\Scripts\python.exe" -m pip install --upgrade pip
if errorlevel 1 goto :failed
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto :failed

echo.
echo 安装完成。以后双击 启动DataBridger.vbs 即可打开程序。
echo.
pause
exit /b 0

:failed
echo.
echo 安装失败。请检查网络、Python 版本和磁盘权限后重试。
echo.
pause
exit /b 1