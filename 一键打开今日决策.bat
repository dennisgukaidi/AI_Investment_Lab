@echo off
cd /d "%~dp0"

if exist "output\decision_latest.md" (
    start "" "output\decision_latest.md"
) else (
    echo 尚未生成 decision_latest.md，请先运行「一键策略扫描.bat」或「一键更新并扫描.bat」
    pause
    exit /b 1
)

if exist "output\chart_dashboard.html" start "" "output\chart_dashboard.html"
if exist "output\decision_latest.csv" start "" "output\decision_latest.csv"
if exist "output\signal_review_latest.md" start "" "output\signal_review_latest.md"
exit /b 0
