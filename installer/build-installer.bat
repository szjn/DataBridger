@echo off
setlocal EnableExtensions
chcp 65001 >nul
cd /d "%~dp0.."

if not exist "dist\DataBridger\DataBridger.exe" (
    echo [错误] 未找到 dist\DataBridger\DataBridger.exe，请先完成程序打包。
    pause
    exit /b 1
)

if not exist "dist\DataBridger\_internal\" (
    echo [错误] 未找到 dist\DataBridger\_internal，onedir 打包产物不完整。
    pause
    exit /b 1
)

set "ISCC="
if exist "%LocalAppData%\Programs\Inno Setup 6\ISCC.exe" set "ISCC=%LocalAppData%\Programs\Inno Setup 6\ISCC.exe"
if exist "%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" set "ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if exist "%ProgramFiles%\Inno Setup 6\ISCC.exe" set "ISCC=%ProgramFiles%\Inno Setup 6\ISCC.exe"

if not defined ISCC (
    echo [错误] 未找到 Inno Setup 6 编译器。
    echo 请先安装 Inno Setup 6，然后重新运行本脚本。
    pause
    exit /b 1
)

"%ISCC%" "installer\DataBridger.iss"
if errorlevel 1 (
    echo [错误] 安装程序编译失败。
    pause
    exit /b 1
)

echo [完成] 安装程序已生成到：%CD%\dist\installer
pause
exit /b 0
