@echo off
chcp 65001 >nul
net session >nul 2>&1
if errorlevel 1 (
  powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b
)
schtasks /end /tn "vidparse" >nul 2>&1
schtasks /delete /tn "vidparse" /f
echo 已卸载 vidparse 服务。项目文件与下载目录未改动。
pause
