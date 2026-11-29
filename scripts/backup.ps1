<#
.SYNOPSIS
  Sauvegarde : bases PostgreSQL (aiorg, n8n), données de l'orchestrateur
  (journal d'audit JSONL), configuration locale. Archive horodatée dans
  backups\ avec rotation.
.DESCRIPTION
  Les dumps sont produits DANS le conteneur puis copiés (docker compose cp) :
  aucune donnée binaire ne transite par un pipe PowerShell (corruption sous 5.1).
  Le fichier .env (secrets) n'est inclus qu'avec -IncludeSecrets ; l'archive
  doit alors être stockée de manière chiffrée (BitLocker, coffre).
#>
[CmdletBinding()]
param([int]$Keep = 14, [switch]$IncludeSecrets)
$ErrorActionPreference = 'Stop'
Import-Module (Join-Path (Split-Path -Parent $MyInvocation.MyCommand.Path) 'lib\Common.psm1') -Force -DisableNameChecking
$root = Get-AiorgRoot
Set-Location $root
$envMap = Read-EnvFile (Get-EnvPath)
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$work = Join-Path $root "backups\tmp-$stamp"
New-Item -ItemType Directory -Path $work -Force | Out-Null

Write-Step "Sauvegarde $stamp"
try {
    foreach ($db in @($envMap['AIORG_DB_NAME'], $envMap['N8N_DB_NAME'])) {
        if (-not $db) { continue }
        Invoke-Compose -Arguments @('exec', '-T', 'postgres', 'pg_dump', '-U', $envMap['POSTGRES_USER'], '-d', $db,
            '-Fc', '-f', "/tmp/$db.dump") -Quiet | Out-Null
        Invoke-Compose -Arguments @('cp', "postgres:/tmp/$db.dump", (Join-Path $work "$db.dump")) -Quiet | Out-Null
        Invoke-Compose -Arguments @('exec', '-T', 'postgres', 'rm', '-f', "/tmp/$db.dump") -Quiet -AllowFail | Out-Null
        Write-Ok "Base $db"
    }
    $r = Invoke-Compose -Arguments @('cp', 'orchestrator:/app/data/.', (Join-Path $work 'orchestrator-data')) -Quiet -AllowFail
    if ($r.Code -eq 0) { Write-Ok 'Données orchestrateur (journal d audit)' }
    $local = Join-Path $root 'config\local'
    if (Test-Path $local) { Copy-Item $local (Join-Path $work 'config-local') -Recurse; Write-Ok 'config\local' }
    if ($IncludeSecrets) { Copy-Item (Get-EnvPath) (Join-Path $work 'env.secret'); Write-Warn2 '.env inclus : stocker l archive chiffrée' }
    $commit = (Invoke-Native -File 'git' -Arguments @('rev-parse', 'HEAD') -Quiet -AllowFail).Output
    Write-Utf8NoBom -Path (Join-Path $work 'MANIFEST.txt') -Text "date=$stamp`ncommit=$commit`nsecrets=$([bool]$IncludeSecrets)`n"
    $zip = Join-Path $root "backups\aiorg-backup-$stamp.zip"
    Compress-Archive -Path (Join-Path $work '*') -DestinationPath $zip -CompressionLevel Optimal
    Protect-File $zip
    Write-Ok "Archive : $zip"
} finally {
    Remove-Item $work -Recurse -Force -ErrorAction SilentlyContinue
}
$old = Get-ChildItem (Join-Path $root 'backups') -Filter 'aiorg-backup-*.zip' | Sort-Object Name -Descending | Select-Object -Skip $Keep
foreach ($o in $old) { Remove-Item $o.FullName -Force; Write-Info2 "Rotation : $($o.Name) supprimée" }
exit 0
