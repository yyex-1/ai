@echo off
cd /d "%~dp0"
py -3.12 study_setup.py
if errorlevel 1 (pause & exit /b 1)
.venv\Scripts\python.exe study_launcher.py menu
pause
