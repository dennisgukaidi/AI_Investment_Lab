# AI Investment Lab - 每日一键（PowerShell，适合计划任务）
# 用法: 右键「使用 PowerShell 运行」；或计划任务指向本脚本
$ErrorActionPreference = "Continue"
Set-Location $PSScriptRoot

$logDir = Join-Path $PSScriptRoot "logs"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$stamp = Get-Date -Format "yyyyMMdd_HHmmss"
$log = Join-Path $logDir "run_daily_$stamp.log"

function Write-Both($msg) {
    $line = "[$(Get-Date -Format 'HH:mm:ss')] $msg"
    Write-Host $line
    Add-Content -Path $log -Value $line -Encoding UTF8
}

Write-Both "==== AI Investment Lab 每日一键开始 ===="
$py = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) {
    Write-Both "[ERR] 未找到 .venv\Scripts\python.exe"
    exit 1
}

Write-Both "运行完整流水线..."
& $py -u (Join-Path $PSScriptRoot "scripts\run_full_pipeline.py") *>> $log
$ec = $LASTEXITCODE
Write-Both "流水线退出码: $ec"

Write-Both "台账回填与复盘..."
& $py -u (Join-Path $PSScriptRoot "scripts\signal_ledger.py") --fill-outcomes --review *>> $log

$decision = Join-Path $PSScriptRoot "output\decision_latest.md"
if (Test-Path $decision) {
    Write-Both "打开决策摘要: $decision"
    Start-Process $decision
} else {
    Write-Both "[WARN] 无 decision_latest.md"
}

$chart = Join-Path $PSScriptRoot "output\chart_dashboard.html"
if (Test-Path $chart) {
    Write-Both "打开图表页面: $chart"
    Start-Process $chart
} else {
    Write-Both "[WARN] 无 chart_dashboard.html"
}

Write-Both "==== 完成。日志: $log ===="
if ($Host.Name -eq "ConsoleHost" -and -not $env:AI_LAB_NO_PAUSE) {
    Read-Host "按 Enter 关闭"
}
exit $ec
