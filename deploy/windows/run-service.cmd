@echo off
rem vidparse 服务启动包装：切到项目目录，日志写入 logs\service.log
cd /d "%~dp0..\.."
if not exist "logs" mkdir "logs"
".venv\Scripts\python.exe" app.py >> "logs\service.log" 2>&1
