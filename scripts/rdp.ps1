param(
    [Parameter(Mandatory, Position=0)]
    [ValidateSet('prepare','start','stop','restart','status')]
    [string]$Command,
    [ValidateSet('demo','live','archive')]
    [string]$Mode,
    [switch]$EnablePaid,
    [switch]$StopDatabase
)

$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path $PSScriptRoot -Parent
Push-Location $projectRoot
try {
    $python = Join-Path $projectRoot '.venv/Scripts/python.exe'
    if ($Command -eq 'prepare') {
        if (-not (Test-Path -LiteralPath $python)) {
            & py -3.12 -m venv .venv
            if ($LASTEXITCODE -ne 0) { throw 'Python 3.12 の仮想環境を作成できませんでした。' }
        }
        & $python -m pip install -r backend/requirements.lock.txt --quiet
        if ($LASTEXITCODE -ne 0) { throw 'Pythonの依存関係を準備できませんでした。' }
        if (-not (Test-Path -LiteralPath 'frontend/node_modules/.bin/vite.cmd')) {
            & npm.cmd --prefix frontend ci
            if ($LASTEXITCODE -ne 0) { throw 'Node.jsの依存関係を準備できませんでした。' }
        }
    } elseif (-not (Test-Path -LiteralPath $python)) {
        throw '最初に .\scripts\rdp.ps1 prepare を実行してください。'
    }
    $options = @($Command)
    if ($Mode) { $options += @('--mode', $Mode) }
    if ($EnablePaid) { $options += '--enable-paid' }
    if ($StopDatabase) { $options += '--stop-database' }
    & $python -X utf8 -B scripts/rdp_runtime.py @options
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} finally {
    Pop-Location
}
