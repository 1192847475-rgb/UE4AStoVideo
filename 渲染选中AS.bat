@echo off
chcp 65001 >nul
cd /d "%~dp0"
title AS Batch Exporter
echo ============================================
echo  AS Batch Exporter
echo  1) 在 UE 的 Content Browser 里 Ctrl 多选 AS 动画
echo  2) 双击本文件，确认列表后按 y 开始
echo ============================================
echo.
where python >nul 2>nul
if %errorlevel%==0 (
    python scripts\run_pipeline.py %*
) else (
    py -3 scripts\run_pipeline.py %*
)
echo.
pause
