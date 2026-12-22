@echo off
setlocal
docker info >nul 2>&1
if errorlevel 1 (
    docker desktop start --timeout 120
    if errorlevel 1 goto failed
)
wsl.exe --cd "%~dp0." -- python3 -u provision.py wait-docker
if errorlevel 1 goto failed
if "%~1"=="--prepare" exit /b 0
wsl.exe --cd "%~dp0." -- python3 -u split.py up %*
if not errorlevel 1 exit /b 0
:failed
if "%~1"=="--prepare" exit /b 1
echo Check Docker Desktop, the default WSL distribution and settings.toml.
pause
exit /b 1
