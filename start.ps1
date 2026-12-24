param(
    [string]$BindAddress = '127.0.0.1',
    [ValidateRange(1, 65535)][int]$Port = 8000
)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$taskPython = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $taskPython)) { throw 'Сначала выполните setup.ps1 с Python 3.12 или новее.' }
$ui = Get-Item -LiteralPath 'frontend\dist\index.html' -ErrorAction SilentlyContinue
$inputs = @('frontend\src', 'frontend\index.html', 'frontend\package.json', 'frontend\package-lock.json', 'frontend\vite.config.ts')
if (-not $ui -or (Get-ChildItem -LiteralPath $inputs -File -Recurse |
        Where-Object { $_.LastWriteTimeUtc -gt $ui.LastWriteTimeUtc } | Select-Object -First 1)) {
    Push-Location -LiteralPath frontend
    try {
        & npm.cmd run build
        if ($LASTEXITCODE -ne 0) { throw 'Не удалось обновить интерфейс KANZLER AI.' }
    } finally { Pop-Location }
}
Write-Host "KANZLER AI: http://127.0.0.1:$Port"
$launcher = @'
import runpy
import sys

sys.path.insert(0, 'backend')
from app.core.config import load_local_env

load_local_env()
runpy.run_module('uvicorn', run_name='__main__')
'@
& $taskPython -c $launcher app.main:app --app-dir backend --host $BindAddress --port $Port --workers 1
exit $LASTEXITCODE
