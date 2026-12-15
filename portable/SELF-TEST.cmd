@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
"%~dp0runtime\python.exe" -I -B -X utf8 "%~dp0KelvinScope\tools\foc_check.py" --self-test
set "RC=%ERRORLEVEL%"
echo.
echo Exit code %RC%
pause
exit /b %RC%
