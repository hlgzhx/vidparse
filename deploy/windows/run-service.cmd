@echo off
rem vidparse service wrapper: switch to project dir, append output to logs\service.log
rem Force UTF-8 so the Chinese banner in the log is not encoded as GBK.
chcp 65001 >nul
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
cd /d "%~dp0..\.."
if not exist "logs" mkdir "logs"
".venv\Scripts\python.exe" app.py >> "logs\service.log" 2>&1
