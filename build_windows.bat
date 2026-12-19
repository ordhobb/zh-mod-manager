@echo off
setlocal enabledelayedexpansion

REM Build a portable single-file Windows executable placed in dist\ModManager.exe
python -m PyInstaller ^
  --noconfirm ^
  --clean ^
  --onefile ^
  --windowed ^
  --name ModManager ^
  --collect-all customtkinter ^
  main.py

if errorlevel 1 (
    echo Build failed.
    exit /b 1
)
echo Built portable Windows executable: dist\ModManager.exe
