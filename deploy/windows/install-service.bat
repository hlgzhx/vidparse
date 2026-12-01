@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0..\.."
set "APP_DIR=%CD%"
set "TASK=vidparse"

net session >nul 2>&1
if errorlevel 1 (
  echo 需要管理员权限，正在提权...
  powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b
)

if not exist "%APP_DIR%\.venv\Scripts\python.exe" (
  echo 未找到 .venv，请先按 README 的「源码部署」安装依赖。
  pause
  exit /b 1
)
if not exist "%APP_DIR%\logs" mkdir "%APP_DIR%\logs"

echo 正在注册计划任务 %TASK%（开机启动，SYSTEM 账户，无需登录）...
schtasks /create /tn "%TASK%" /tr "\"%APP_DIR%\deploy\windows\run-service.cmd\"" /sc onstart /ru SYSTEM /rl HIGHEST /f
if errorlevel 1 (
  echo 注册失败：请确认当前窗口已以管理员身份运行。
  pause
  exit /b 1
)

schtasks /run /tn "%TASK%" >nul 2>&1
echo.
echo 已注册并尝试启动。
echo   启动  deploy\windows\start-service.bat
echo   停止  deploy\windows\stop-service.bat
echo   卸载  deploy\windows\uninstall-service.bat
echo   日志  %APP_DIR%\logs\service.log
echo   地址  启动日志里的「访问 http://...」一行
pause
