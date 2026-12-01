@echo off
chcp 65001 >nul
net session >nul 2>&1
if errorlevel 1 (
  powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b
)
schtasks /run /tn "vidparse"
if errorlevel 1 (echo 启动失败：任务可能未安装，先运行 install-service.bat) else (echo 已启动。)
pause
