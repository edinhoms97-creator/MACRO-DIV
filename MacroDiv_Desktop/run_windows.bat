@echo off
cd /d "%~dp0"
if exist "dist\MACRODIV.exe" (
  start "" "dist\MACRODIV.exe"
) else (
  echo Execute build_windows.bat primeiro.
  pause
)
