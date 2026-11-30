<#
.SYNOPSIS
  Ouvre la console de supervision (grand workflow global) dans le navigateur.
.DESCRIPTION
  La console est servie par l'orchestrateur sur http://127.0.0.1:8800/ui (local uniquement).
  Elle demande le jeton AIORG_API_TOKEN du fichier .env. Avec -CopyToken, le jeton est copié
  dans le presse-papiers (jamais affiché) pour être collé dans la page.
.EXAMPLE
  .\scripts\ui.ps1 -CopyToken
#>
[CmdletBinding()]
param([switch]$CopyToken)
$ErrorActionPreference = 'Stop'
Import-Module (Join-Path $PSScriptRoot 'lib\Common.psm1') -Force

$url = 'http://127.0.0.1:8800/ui'
try {
    Invoke-RestMethod -Uri 'http://127.0.0.1:8800/health' -TimeoutSec 5 | Out-Null
} catch {
    Write-Fail "orchestrateur injoignable sur 127.0.0.1:8800 : lancer scripts\start.ps1"
    exit 1
}
if ($CopyToken) {
    $m = Read-EnvFile (Get-EnvPath)
    if ($m['AIORG_API_TOKEN']) {
        Set-Clipboard -Value $m['AIORG_API_TOKEN']
        Write-Ok 'jeton copié dans le presse-papiers (collez-le dans la page, puis videz le presse-papiers)'
    } else {
        Write-Warn2 'AIORG_API_TOKEN absent du fichier .env'
    }
}
Start-Process $url
Write-Ok "console ouverte : $url"
