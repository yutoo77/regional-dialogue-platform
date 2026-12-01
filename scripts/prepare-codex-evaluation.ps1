param(
    [string]$OutputDirectory = '.local/codex-evaluations/pilot-v1',
    [switch]$InspectOnly
)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path $PSScriptRoot -Parent
Push-Location $projectRoot
try {
    $taskPython = Join-Path $projectRoot '.venv/Scripts/python.exe'
    if (-not (Test-Path -LiteralPath $taskPython)) {
        throw '先にREADMEのローカルセットアップを実行してください。'
    }
    $taskTools = Join-Path $projectRoot '.local/codex-cli-tools'
    $taskPackage = Join-Path $taskTools 'node_modules/@openai/codex/package.json'
    if (-not (Test-Path -LiteralPath $taskPackage)) {
        npm install --prefix $taskTools --no-save --ignore-scripts --no-package-lock --no-audit --no-fund '@openai/codex@0.167.0'
        if ($LASTEXITCODE -ne 0) { throw '評価用CLIのローカル導入に失敗しました。' }
    }
    $taskVersion = (Get-Content -LiteralPath $taskPackage -Raw | ConvertFrom-Json).version
    if ($taskVersion -ne '0.167.0') {
        throw '評価用CLIは0.167.0を前提としています。既存の評価用ツールを確認してください。'
    }
    $taskBinaries = @(Get-ChildItem -LiteralPath (Join-Path $taskTools 'node_modules') -Recurse -Filter codex.exe)
    if ($taskBinaries.Count -ne 1) { throw '評価用CLIの実行ファイルを一意に特定できません。' }
    $taskCli = $taskBinaries[0].FullName
    & $taskPython -m evaluation.codex_cli.cli inspect --executable $taskCli
    if ($LASTEXITCODE -ne 0) { throw 'CLIの読み取り検査に失敗しました。' }
    if (-not $InspectOnly) {
        & $taskPython -m evaluation.codex_cli.cli plan
        if ($LASTEXITCODE -ne 0) { throw '評価条件の事前検査に失敗しました。' }
        & $taskPython -m evaluation.codex_cli.cli prepare --executable $taskCli --output $OutputDirectory
        if ($LASTEXITCODE -ne 0) { throw '評価の準備に失敗しました。既存の出力は上書きしません。' }
    }
    Write-Host 'モデル生成は開始していません。認証情報とAPIキーの値は出力していません。'
} finally { Pop-Location }
