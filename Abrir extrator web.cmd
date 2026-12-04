@echo off
cd /d "%~dp0"
where python.exe >nul 2>nul
if errorlevel 1 (
    echo Python para Windows nao encontrado.
    pause
    exit /b 1
)
python.exe -B app.py
if errorlevel 1 pause
