@echo off
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" jerry.py
) else (
    py -3.13 jerry.py
)
pause
