@echo off
where py >nul 2>nul
if errorlevel 1 (
  echo Python is not installed on this laptop.
  echo Install it from the page that opens now, then double-click this file again.
  start https://www.python.org/downloads/
  pause
  exit /b 1
)
py -3.14 -c "" >nul 2>nul
if errorlevel 1 (py "%~dp0program\install.py") else (py -3.14 "%~dp0program\install.py")
pause
