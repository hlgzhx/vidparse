@echo off
chcp 65001 >nul
net session >nul 2>&1
if errorlevel 1 (
  powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b
)
schtasks /end /tn "vidparse"
if errorlevel 1 (echo 停止失败：任务可能未在运行。) else (echo 已停止。)
pause
