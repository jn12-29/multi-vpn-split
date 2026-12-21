@echo off
call "%~dp0install.cmd" --uninstall
if errorlevel 1 pause
