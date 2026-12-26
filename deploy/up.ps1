# 一键构建并启动（Windows PowerShell）
# 用法：powershell -ExecutionPolicy Bypass -File deploy\up.ps1 [-NoBuild] [-AllowMissing]
param(
  [switch]$NoBuild,
  [switch]$AllowMissing
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
  Write-Host "未检测到 docker，请先安装 Docker Desktop。" -ForegroundColor Red
  exit 1
}
try {
  docker compose version | Out-Null
  $dc = @("docker", "compose")
} catch {
  if (Get-Command docker-compose -ErrorAction SilentlyContinue) {
    $dc = @("docker-compose")
  } else {
    Write-Host "未检测到 docker compose，请更新 Docker Desktop。" -ForegroundColor Red
    exit 1
  }
}

if (-not (Test-Path ".env")) {
  Copy-Item ".env.example" ".env"
  Write-Host "[init] 已生成 .env（来自 .env.example），建议先设置 NJUPT_API_TOKEN。" -ForegroundColor Yellow
}

$missing = $false
if (-not (Test-Path "data/index/docs.jsonl")) {
  Write-Host "[缺少] data/index/docs.jsonl —— 先在本地运行 python scripts/run_data_pipeline.py 或上传 data/index" -ForegroundColor Yellow
  $missing = $true
}
if (-not (Test-Path "models/bge-small-zh-v1.5")) {
  Write-Host "[缺少] models/bge-small-zh-v1.5 —— 运行: python scripts/download_models.py embed" -ForegroundColor Yellow
  $missing = $true
}
if ($missing -and -not $AllowMissing) {
  Write-Host "请补齐上述文件后重试（或加 -AllowMissing 跳过检查）。" -ForegroundColor Red
  exit 1
}

$argsList = @("-f", "deploy/docker-compose.yml", "up", "-d")
if (-not $NoBuild) { $argsList += "--build" }
& $dc[0] $($dc[1..($dc.Length - 1)]) @argsList

$port = if ($env:NJUPT_WEB_PORT) { $env:NJUPT_WEB_PORT } else { "8080" }
Write-Host ""
Write-Host "服务已启动：" -ForegroundColor Green
Write-Host "  前端页面   http://127.0.0.1:$port"
Write-Host "  后端健康   http://127.0.0.1:$port/api/health"
Write-Host "  管理页     http://127.0.0.1:$port/admin"
Write-Host "查看日志： docker compose -f deploy/docker-compose.yml logs -f api"
