param([string]$Python)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot

$venvPython = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
$pythonVersion = 'import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)'
if (-not (Test-Path -LiteralPath $venvPython)) {
    $launcherArgs = @()
    if (-not $Python) {
        $Python = 'python'
        if (Get-Command py.exe -ErrorAction SilentlyContinue) {
            $launcherExitCode = & {
                $ErrorActionPreference = 'SilentlyContinue'
                & py.exe -3.12 -c $pythonVersion *> $null
                $LASTEXITCODE
            }
            if ($launcherExitCode -eq 0) {
                $Python = 'py.exe'
                $launcherArgs = @('-3.12')
            }
        }
    }
    & $Python @launcherArgs -c $pythonVersion
    if ($LASTEXITCODE -ne 0) { throw 'Укажите Python 3.12+: .\setup.ps1 -Python <путь к python.exe>' }
    & $Python @launcherArgs -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw 'Не удалось создать виртуальное окружение.' }
}
& $venvPython -c $pythonVersion
if ($LASTEXITCODE -ne 0) { throw 'Существующее окружение .venv требует Python 3.12 или новее.' }
if (-not (Get-Command node.exe -ErrorAction SilentlyContinue) -or
    -not (Get-Command npm.cmd -ErrorAction SilentlyContinue)) {
    throw 'Установите Node.js с npm и добавьте их в PATH.'
}
& node.exe -e "const [major, minor] = process.versions.node.split('.').map(Number); process.exit(major >= 24 || (major === 22 && minor >= 13) ? 0 : 1);"
if ($LASTEXITCODE -ne 0) { throw 'Требуется Node.js 22.13+ (ветка 22) или 24+.' }

& $venvPython -m pip install -r requirements.lock.txt
if ($LASTEXITCODE -ne 0) { throw 'Не удалось установить зависимости Python.' }
& $venvPython -m pip check
if ($LASTEXITCODE -ne 0) { throw 'Обнаружены несовместимые зависимости Python.' }
Push-Location -LiteralPath frontend
try {
    & npm.cmd ci
    if ($LASTEXITCODE -ne 0) { throw 'Не удалось установить зависимости frontend.' }
    & npm.cmd run build
    if ($LASTEXITCODE -ne 0) { throw 'Не удалось собрать frontend.' }
} finally { Pop-Location }
Write-Host 'Установка завершена. Запуск: .\start.ps1'
