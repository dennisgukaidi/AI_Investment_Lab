@echo off
setlocal EnableExtensions
set "PYTHONIOENCODING=gbk"
cd /d "%~dp0"

title AI Investment Lab - 策略扫描
echo ============================================================
echo   AI Investment Lab  一键策略扫描（不重新拉全量数据）
echo   适用: 数据已更新，只想快速出决策摘要
echo ============================================================
echo.

if not exist "logs" mkdir logs
for /f "tokens=1-3 delims=/ " %%a in ("%DATE%") do set D=%%a%%b%%c
set "LOG=logs\run_radar_%RANDOM%.log"

if not exist ".venv\Scripts\python.exe" (
    echo [ERR] 未找到 .venv\Scripts\python.exe
    pause
    exit /b 1
)

echo 正在扫描...
".venv\Scripts\python.exe" -u scripts\strategy_radar.py --verbose
set "EC=%ERRORLEVEL%"

echo.
".venv\Scripts\python.exe" -u scripts\signal_ledger.py --fill-outcomes --review

if exist "output\decision_latest.md" (
    start "" "output\decision_latest.md"
)

echo.
if "%EC%"=="0" (echo [OK] 完成) else (echo [WARN] 退出码 %EC%)
echo 决策摘要: output\decision_latest.md
echo 决策表:   output\decision_latest.csv
echo 信号复盘: output\signal_review_latest.md
echo.
pause
endlocal
exit /b %EC%
