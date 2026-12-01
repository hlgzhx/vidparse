@echo off
chcp 65001 >nul
cd /d "%~dp0"
title vidparse

if not exist ".venv\Scripts\python.exe" (
  echo 未找到 .venv，请先按 README 的「源码部署」安装依赖。
  pause
  exit /b 1
)

for /f "usebackq delims=" %%u in (`".venv\Scripts\python.exe" app.py --url`) do set "URL=%%u"

echo 正在启动 vidparse ...
start "vidparse" /min ".venv\Scripts\python.exe" app.py
timeout /t 3 >nul
start "" "%URL%"
echo.
echo   访问 %URL%
echo   口令 见 config.env 中的 VIDPARSE_PASS
echo   关闭服务窗口即停止服务。
timeout /t 5 >nul
