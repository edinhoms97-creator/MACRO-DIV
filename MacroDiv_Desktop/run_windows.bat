@echo off
cd /d "%~dp0"
if exist "dist\MacroDiv_Desktop.exe" (
  start "" "dist\MacroDiv_Desktop.exe"
) else (
  echo Execute build_windows.bat primeiro.
  pause
)
