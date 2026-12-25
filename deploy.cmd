@echo off
setlocal
title AlphaForge Quant - Docker
set "launch="
if "%~1"=="" set "launch=-OpenBrowser"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\start.ps1" %launch% %*
if errorlevel 1 (
    echo Deployment failed. See the error above.
    pause
    exit /b 1
)
exit /b 0
