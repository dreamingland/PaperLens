$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot

if (-not (Test-Path "$root\config\api_models.json")) {
    Write-Warning "未找到 config\api_models.json；文献库/PDF/笔记仍可用，导读/问答/文献发现需要模型配置。"
    Write-Host "可从 config\api_models.example.json 复制并填入密钥。"
}

$backendCommand = "`$env:PYTHONUTF8='1'; Set-Location '$root\backend'; python -m uvicorn app.main:app --reload --port 8765"
$frontendCommand = "Set-Location '$root\frontend'; npm run dev"

Start-Process powershell -ArgumentList "-NoExit", "-Command", $backendCommand
Start-Sleep -Seconds 2
Start-Process powershell -ArgumentList "-NoExit", "-Command", $frontendCommand

Write-Host "后端: http://127.0.0.1:8765"
Write-Host "前端: http://127.0.0.1:5173"
