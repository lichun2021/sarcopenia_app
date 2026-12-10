@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0" || exit /b 1

powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0build_release.ps1" %*
if errorlevel 1 (
    echo.
    echo 构建失败，请查看上方错误信息。
    pause
    exit /b 1
)

echo.
pause
