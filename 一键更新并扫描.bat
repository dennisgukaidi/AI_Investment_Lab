@echo off
setlocal EnableExtensions
set "PYTHONIOENCODING=gbk"
cd /d "%~dp0"

title AI Investment Lab - 每日一键更新
echo ============================================================
echo   AI Investment Lab  每日一键：更新数据 + 策略扫描 + 决策摘要
echo   目录: %CD%
echo   时间: %DATE% %TIME%
echo ============================================================
echo.

if not exist "logs" mkdir logs
set "LOG=logs\run_daily_last.log"

if not exist ".venv\Scripts\python.exe" (
    echo [ERR] 未找到虚拟环境 .venv
    echo       请先在本目录执行: python -m venv .venv
    echo       然后: .venv\Scripts\pip install ib_insync pandas numpy yfinance textblob
    pause
    exit /b 1
)

SET "TEE_CMD=powershell -NoProfile -ExecutionPolicy Bypass -Command"

echo [1/3] 运行完整流水线（实时输出 + 写入日志 %LOG%）...
echo.

".venv\Scripts\python.exe" -u scripts\run_full_pipeline.py 2>&1 | %TEE_CMD% "$input | ForEach-Object { $_; $_ | Out-File -FilePath '%LOG%' -Encoding utf8 -Append }"
set "EC=%ERRORLEVEL%"

echo.
if "%EC%"=="0" (
    echo [OK] 流水线结束，退出码 0
) else (
    echo [WARN] 流水线退出码 %EC% - 请查看上方日志
)

echo.
echo [2/3] 台账回填与复盘（若雷达已写入信号）...
".venv\Scripts\python.exe" -u scripts\signal_ledger.py --fill-outcomes --review 2>&1 | %TEE_CMD% "$input | ForEach-Object { $_; $_ | Out-File -FilePath '%LOG%' -Encoding utf8 -Append }"

echo.
echo [3/3] 打开今日决策摘要和图表页面...
if exist "output\decision_latest.md" (
    start "" "output\decision_latest.md"
) else (
    echo [WARN] 未找到 output\decision_latest.md
)
if exist "output\chart_dashboard.html" (
    start "" "output\chart_dashboard.html"
) else (
    echo [WARN] 未找到 output\chart_dashboard.html
)
if exist "output\decision_latest.csv" (
    echo       CSV: output\decision_latest.csv
)
if exist "output\signal_review_latest.md" (
    echo       复盘: output\signal_review_latest.md
)

echo.
echo ============================================================
echo   完成。优先阅读: output\decision_latest.md
echo   图表页面: output\chart_dashboard.html
echo   完整日志: %LOG%
echo ============================================================
echo.
pause
endlocal
exit /b %EC%
