param(
    [string]$BindAddress = '127.0.0.1',
    [ValidateRange(1, 65535)][int]$Port = 8000
)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$taskPython = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $taskPython)) { throw 'Сначала выполните setup.ps1 с Python 3.12 или новее.' }
if (-not (Test-Path -LiteralPath 'frontend\dist\index.html')) { throw 'Сначала выполните npm run build в папке frontend.' }
Write-Host "KANZLER AI: http://127.0.0.1:$Port"
& $taskPython -m uvicorn app.main:app --app-dir backend --host $BindAddress --port $Port --workers 1
exit $LASTEXITCODE
