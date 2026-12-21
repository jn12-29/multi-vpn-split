@echo off
setlocal
set "PYTHONUTF8=1"
pushd "%~dp0" || exit /b 1
where uv.exe >nul 2>&1
if errorlevel 1 (
    echo VPN Hub needs uv on Windows for the isolated installer.
    echo Install uv and reopen this installer.
    echo   winget install --id astral-sh.uv -e
    if not "%~1"=="" goto failed
    where winget.exe >nul 2>&1
    if errorlevel 1 goto failed
    choice /M "Install uv using winget now"
    if errorlevel 2 goto failed
    winget install --id astral-sh.uv -e
    echo Please reopen install.cmd after uv is available.
    goto failed
)
uv run --script install.py %*
if errorlevel 1 goto failed
popd
exit /b 0
:failed
popd
if "%~1"=="" pause
exit /b 1
