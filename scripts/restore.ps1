<#
.SYNOPSIS
  Restaure une archive produite par backup.ps1 (bases aiorg et n8n).
.DESCRIPTION
  Opération DESTRUCTIVE pour l'état courant des bases : confirmation exigée.
  Une sauvegarde de l'état actuel est réalisée avant restauration.
#>
[CmdletBinding()]
param([Parameter(Mandatory)][string]$Archive, [switch]$Force)
$ErrorActionPreference = 'Stop'
Import-Module (Join-Path (Split-Path -Parent $MyInvocation.MyCommand.Path) 'lib\Common.psm1') -Force -DisableNameChecking
$root = Get-AiorgRoot
Set-Location $root
if (-not (Test-Path $Archive)) { Write-Fail "Archive introuvable : $Archive"; exit 1 }
if (-not $Force) {
    $a = Read-Host "Restaurer $Archive ? Les bases actuelles seront remplacées (une sauvegarde préalable est faite). Tapez RESTAURER"
    if ($a -ne 'RESTAURER') { Write-Info2 'Annulé.'; exit 0 }
}
& (Join-Path $PSScriptRoot 'backup.ps1')
$envMap = Read-EnvFile (Get-EnvPath)
$work = Join-Path $root "backups\restore-$(Get-Date -Format yyyyMMddHHmmss)"
Expand-Archive -Path $Archive -DestinationPath $work
try {
    Invoke-Compose -Arguments @('stop', 'orchestrator', 'n8n') | Out-Null
    foreach ($pair in @(@($envMap['AIORG_DB_NAME'], $envMap['AIORG_DB_USER']), @($envMap['N8N_DB_NAME'], $envMap['N8N_DB_USER']))) {
        $db = $pair[0]; $owner = $pair[1]
        $dump = Join-Path $work "$db.dump"
        if (-not (Test-Path $dump)) { Write-Warn2 "Pas de dump pour $db"; continue }
        Invoke-Compose -Arguments @('cp', $dump, "postgres:/tmp/$db.dump") -Quiet | Out-Null
        Invoke-Compose -Arguments @('exec', '-T', 'postgres', 'pg_restore', '-U', $envMap['POSTGRES_USER'], '-d', $db,
            '--clean', '--if-exists', '--no-owner', "--role=$owner", "/tmp/$db.dump") -AllowFail | Out-Null
        Invoke-Compose -Arguments @('exec', '-T', 'postgres', 'rm', '-f', "/tmp/$db.dump") -Quiet -AllowFail | Out-Null
        Write-Ok "Base $db restaurée"
    }
} finally {
    Invoke-Compose -Arguments @('start', 'orchestrator', 'n8n') | Out-Null
    Remove-Item $work -Recurse -Force -ErrorAction SilentlyContinue
}
if (Wait-HttpOk -Url 'http://127.0.0.1:8800/health' -TimeoutSec 180) { Write-Ok 'Services redémarrés' }
