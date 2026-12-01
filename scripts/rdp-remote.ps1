param(
    [Parameter(Mandatory, Position=0)]
    [ValidateSet('prepare','rehearse','start','tailscale','share-tailscale','status','stop','named-setup','named-start','named-status','named-stop')]
    [string]$Command
)

$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path $PSScriptRoot -Parent
Push-Location $projectRoot
try {
    if ($Command -eq 'share-tailscale') {
        $state = Get-Content -LiteralPath '.local/rdp-remote/active.json' -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($state.kind -ne 'tailscale' -or $state.origin -notmatch '^https://[a-z0-9.-]+\.ts\.net$' -or
            $state.local_port -lt 1024 -or $state.local_port -gt 65535) {
            throw '先に .\scripts\rdp-remote.ps1 tailscale で検証用RDPを起動してください。'
        }
        $tailscale = (Get-Command tailscale.exe -ErrorAction Stop).Source
        $existing = & $tailscale serve status --json | Out-String
        if ($LASTEXITCODE -ne 0 -or $existing.Trim() -notin @('', '{}', 'null')) {
            throw '既存のTailscale Serve設定を確認してください。設定は上書きしません。'
        }
        & $tailscale serve --https=443 "http://127.0.0.1:$($state.local_port)"
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        return
    }
    $python = Join-Path $projectRoot '.venv/Scripts/python.exe'
    if (-not (Test-Path -LiteralPath $python)) {
        throw '先に .\scripts\rdp.ps1 prepare で依存関係を用意してください。'
    }
    if ($Command -eq 'named-setup') {
        $directory = Join-Path $projectRoot '.local/rdp-remote/named'
        if ((Test-Path -LiteralPath (Join-Path $directory 'access.json')) -or
            (Test-Path -LiteralPath (Join-Path $directory 'tunnel.token'))) {
            throw '設定ファイルが既にあります。変更するときは運用手順に沿って手元で編集してください。'
        }
        $folder = New-Item -ItemType Directory -Force -Path $directory
        if ($folder.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw '通常のローカルフォルダーを使用してください。' }
        $owner = [Security.Principal.WindowsIdentity]::GetCurrent().User
        $acl = [Security.AccessControl.DirectorySecurity]::new()
        $acl.SetOwner($owner)
        $acl.SetAccessRuleProtection($true, $false)
        $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new(
            $owner, 'FullControl', 'ContainerInherit, ObjectInherit', 'None', 'Allow'))
        Set-Acl -LiteralPath $directory -AclObject $acl
    }
    if ($Command -eq 'prepare') {
        if ([System.Runtime.InteropServices.RuntimeInformation]::OSArchitecture.ToString() -ne 'X64') {
            throw 'この確認手順のcloudflaredはWindows x64向けです。'
        }
        $toolDirectory = Join-Path $projectRoot '.local/rdp-remote/tools'
        New-Item -ItemType Directory -Force $toolDirectory | Out-Null
        $exe = Join-Path $toolDirectory 'cloudflared.exe'
        $expected = '341deda3db5ec498a0482254d6c38c0b7cf01a30c37bb5dd95d2216d08955e35'
        if (-not (Test-Path -LiteralPath $exe)) {
            $download = Join-Path $toolDirectory 'cloudflared.download'
            Invoke-WebRequest 'https://github.com/cloudflare/cloudflared/releases/download/2026.11.1/cloudflared-windows-amd64.exe' -OutFile $download
            if ((Get-FileHash -LiteralPath $download).Hash -ne $expected) { throw '公式ファイルのハッシュと一致しません。' }
            Move-Item -LiteralPath $download -Destination $exe
        }
        if ((Get-FileHash -LiteralPath $exe).Hash -ne $expected) { throw '公式ファイルのハッシュと一致しません。' }
        $helpText = & $exe tunnel --help | Out-String
        if ($LASTEXITCODE -ne 0 -or $helpText -notmatch '--allowed-mail') { throw 'メール制限付きQuick Tunnelを確認できません。' }

        $work = (Resolve-Path -LiteralPath '.local/rdp-remote').Path
        $cert = Join-Path $work 'rehearsal-cert.pem'
        $key = Join-Path $work 'rehearsal-key.pem'
        if (-not (Test-Path -LiteralPath $cert) -or -not (Test-Path -LiteralPath $key)) {
            if ((Test-Path -LiteralPath $cert) -or (Test-Path -LiteralPath $key)) {
                throw 'ローカルHTTPSの証明書と鍵は一組で準備してください。'
            }
            $wslWork = (& wsl.exe -d Ubuntu --exec wslpath -a $work).Trim()
            if ($LASTEXITCODE -ne 0 -or -not $wslWork.StartsWith('/mnt/')) { throw '証明書の出力先を確認できません。' }
            $certificateArgs = @('req','-x509','-newkey','rsa:2048','-noenc','-days','365',
                '-keyout',"$wslWork/rehearsal-key.pem",'-out',"$wslWork/rehearsal-cert.pem",
                '-subj','/CN=127.0.0.1','-addext','subjectAltName=IP:127.0.0.1')
            & wsl.exe -d Ubuntu --exec openssl @certificateArgs 2>$null
            if ($LASTEXITCODE -ne 0) { throw 'ローカル試験用の証明書を作成できませんでした。' }
        }
    }
    & $python -X utf8 -B scripts/rdp_remote.py $Command
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} finally {
    Pop-Location
}
