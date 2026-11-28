@echo off
chcp 65001 >nul
title Qishui Auto Helper
REM 直接用源码运行（需先 pip install -r requirements.txt，并确保 adb 在 PATH 中）
"%~dp0.venv\Scripts\python.exe" "%~dp0qishui_auto.py" 2>nul || python "%~dp0qishui_auto.py"
echo.
pause
