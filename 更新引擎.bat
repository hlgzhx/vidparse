@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo ============================================
echo  更新解析引擎（站点改版、解析失败时执行）
echo ============================================
echo.

echo [1/2] 更新 yt-dlp 引擎...
".venv\Scripts\python.exe" -m pip install -U yt-dlp
if errorlevel 1 (
    echo       yt-dlp 更新失败，请检查网络或换用国内镜像
) else (
    echo       yt-dlp 更新完成
)
echo.

echo [2/2] 更新小红书引擎 XHS-Downloader...
set "ZIP=%TEMP%\xhs_engine.zip"
set "TMPDIR=%TEMP%\xhs_engine_new"

if exist "%ZIP%" del /f /q "%ZIP%"
if exist "%TMPDIR%" rmdir /s /q "%TMPDIR%"

echo       正在下载最新源码（约 4MB，GitHub 可能较慢）...
curl -L --max-time 300 -o "%ZIP%" "https://codeload.github.com/JoeanAmier/XHS-Downloader/zip/refs/heads/master"
if not exist "%ZIP%" (
    echo       下载失败，跳过引擎更新，现有版本继续可用
    goto done
)

echo       解压中...
powershell -NoProfile -ExecutionPolicy Bypass -Command "Expand-Archive -Force -Path '%ZIP%' -DestinationPath '%TMPDIR%'" >nul 2>&1
if not exist "%TMPDIR%\XHS-Downloader-master" (
    echo       解压失败，跳过引擎更新
    goto done
)

if exist "engine\xhs.bak" rmdir /s /q "engine\xhs.bak"
if exist "engine\xhs" move "engine\xhs" "engine\xhs.bak" >nul
move "%TMPDIR%\XHS-Downloader-master" "engine\xhs" >nul
if errorlevel 1 (
    echo       替换失败，正在回滚...
    if exist "engine\xhs.bak" move "engine\xhs.bak" "engine\xhs" >nul
    goto done
)

echo       安装引擎依赖...
".venv\Scripts\python.exe" -m pip install -q -r "engine\xhs\requirements.txt"
echo       小红书引擎更新完成

:done
del /f /q "%ZIP%" 2>nul
rmdir /s /q "%TMPDIR%" 2>nul
echo.
echo 全部完成，重启服务生效。
pause
