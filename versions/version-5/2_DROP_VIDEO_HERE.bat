@echo off
if "%~1"=="" (
  echo Drag your raw video onto this file.
  pause
  exit /b 1
)
py "%~dp0program\clean_video.py" "%~1"
pause
