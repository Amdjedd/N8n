<#
.SYNOPSIS
  Arrête la pile. Les données (volumes Docker) sont TOUJOURS conservées.
.PARAMETER Down
  Supprime aussi les conteneurs (les volumes restent intacts).
.PARAMETER Emergency
  Active d'abord l'arrêt d'urgence logiciel (missions stoppées, actions bloquées).
#>
[CmdletBinding()]
param([switch]$Down, [switch]$Emergency)
$ErrorActionPreference = 'Stop'
Import-Module (Join-Path (Split-Path -Parent $MyInvocation.MyCommand.Path) 'lib\Common.psm1') -Force -DisableNameChecking
Set-Location (Get-AiorgRoot)

if ($Emergency) {
    try {
        Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:8800/killswitch' -Headers (Get-ApiHeaders) `
            -ContentType 'application/json' -Body '{"active": true}' -TimeoutSec 10 | Out-Null
        Write-Ok "Arrêt d'urgence activé"
    } catch { Write-Warn2 "Arrêt d'urgence logiciel impossible (API injoignable) : arrêt des conteneurs" }
}
if ($Down) { Invoke-Compose -Arguments @('down') | Out-Null; Write-Ok 'Conteneurs supprimés (volumes conservés)' }
else { Invoke-Compose -Arguments @('stop') | Out-Null; Write-Ok 'Services arrêtés' }
