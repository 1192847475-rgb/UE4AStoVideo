@echo off
chcp 65001 >nul
cd /d "%~dp0"
title UE4AStoVideo · 发布 Release
echo ============================================
echo   1) 压缩使用版 ..\UE4AStoVideo 成 zip
echo   2) 打 tag 并推送
echo   3) 建 GitHub Release 并上传 zip
echo ============================================
echo.
echo 前置：
echo   - 改过源码，先跑一次「打包发布.bat」
echo   - 第一次发布需要本机登录过 GitHub（git push 成功过一次即可）
echo.
set "PYEXE="
if not exist "config\settings.local.json" goto :try_path
for /f "tokens=1,* delims=:" %%a in ('findstr /c:"python_exe" "config\settings.local.json"') do set "PYEXE=%%b"
if not defined PYEXE goto :try_path
set "PYEXE=%PYEXE:"=%"
set "PYEXE=%PYEXE:,=%"
for /f "tokens=* delims= " %%i in ("%PYEXE%") do set "PYEXE=%%i"
if not exist "%PYEXE%" goto :try_path
goto :run

:try_path
for /f "delims=" %%i in ('where python 2^>nul') do if not defined PYEXE set "PYEXE=%%i"
if not defined PYEXE (
    echo 找不到 Python。请在 config\settings.local.json 里填 python_exe，或把 python 加入 PATH。
    pause
    exit /b 1
)

:run
echo 使用的解释器: %PYEXE%
echo.
"%PYEXE%" scripts\publish_release.py --upload
if errorlevel 1 goto :fail

echo.
echo ============================================
echo   发布完成，上面有 Release 和下载链接
echo ============================================
pause
exit /b 0

:fail
echo.
echo 发布中断，看上面对应的报错信息（常见：没登录 GitHub、tag 已存在）。
pause
exit /b 1
