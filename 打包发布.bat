@echo off
chcp 65001 >nul
cd /d "%~dp0"
title UE4AStoVideo · 打包发布
echo ============================================
echo   1) 打包 UE4AStoVideo.exe
echo   2) 生成使用版 ..\UE4AStoVideo
echo ============================================
echo.
echo 注意：打包期间不要用这个 exe 跑渲染；
echo       如果 exe 正在运行，新版会先被改名成 .old。
echo.

rem ---- 优先用配置里指定的 Python（config\settings.local.json 的 python_exe）----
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
echo 打包用的解释器: %PYEXE%
echo.
"%PYEXE%" scripts\build_exe.py
if errorlevel 1 goto :fail

echo.
"%PYEXE%" scripts\build_release.py
if errorlevel 1 goto :fail

echo.
echo ============================================
echo   完成
echo   开发库: %~dp0
echo   使用版: %~dp0..\UE4AStoVideo
echo ============================================
echo.
echo 使用版里若正在运行旧窗口，关掉重开才会用上新版。
pause
exit /b 0

:fail
echo.
echo 打包中断，看上面对应的报错信息。
pause
exit /b 1
