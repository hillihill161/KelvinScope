@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
if not exist "%~dp0runtime\python.exe" (
  echo Please extract the complete ZIP to a writable folder before running.
  pause
  exit /b 2
)
"%~dp0runtime\python.exe" -I -B -X utf8 "%~dp0KelvinScope\tools\foc_check.py" %*
set "RC=%ERRORLEVEL%"
echo.
echo Exit code %RC%
pause
exit /b %RC%
