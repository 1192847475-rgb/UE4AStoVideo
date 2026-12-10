@echo off
chcp 65001 >nul
cd /d "%~dp0"
title UE4AStoVideo
echo ============================================
echo  AS 批量渲染
echo  浏览器会自动打开界面，关掉本窗口即停止服务
echo ============================================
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
"%PYEXE%" scripts\gui_server.py
goto :eof

:try_path
where python >nul 2>nul
if %errorlevel%==0 (
    python scripts\gui_server.py
    goto :eof
)
where py >nul 2>nul
if %errorlevel%==0 (
    py -3 scripts\gui_server.py
    goto :eof
)
echo 找不到 Python。请在 config\settings.local.json 里填 python_exe，或把 python 加入 PATH。
pause
