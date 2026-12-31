@echo off
setlocal
cd /d "%~dp0"

where py >nul 2>nul
if errorlevel 1 (
  echo Python 3 nao encontrado. Instale Python 3.10 ou superior.
  exit /b 1
)

py -3 -m venv .venv
if errorlevel 1 exit /b 1
call .venv\Scripts\activate.bat
if errorlevel 1 exit /b 1

python -m pip install --upgrade pip
python -m pip install -r requirements-build.txt
if errorlevel 1 exit /b 1

pyinstaller --noconfirm --clean MacroDiv_Desktop.spec
if errorlevel 1 exit /b 1

echo.
echo Build concluido: dist\MacroDiv_Desktop.exe
echo Execute em Windows com Chrome/Chromium instalado.
endlocal
