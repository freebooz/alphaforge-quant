@echo off
setlocal
title AlphaForge Quant - Docker
set "launch="
if /i "%~1"=="-Isolated" (
    powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\verify-docker.ps1" %*
    if errorlevel 1 exit /b 1
    exit /b 0
)
if "%~1"=="" set "launch=-OpenBrowser -Watch"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\start.ps1" %launch% %*
if errorlevel 1 (
    echo Deployment failed. See the error above.
    pause
    exit /b 1
)
exit /b 0
