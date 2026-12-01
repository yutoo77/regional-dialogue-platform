param([ValidateSet('8065')][int]$Port = 8065)
$ErrorActionPreference = 'Stop'
& (Join-Path $PSScriptRoot 'rdp.ps1') start
