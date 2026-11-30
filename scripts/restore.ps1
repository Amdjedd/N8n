<#
.SYNOPSIS
  Restaure une archive produite par backup.ps1.

.DESCRIPTION
  -Target test (défaut)  : restauration dans un environnement ISOLÉ et éphémère
                           (délègue à verify-backup.ps1 -RestoreTest). Aucun
                           impact sur la production.
  -Target production     : remplace les bases aiorg et n8n de production.
                           Étapes : vérification de l'archive -> sauvegarde
                           de l'état actuel (manual, tag pre-restore) ->
                           confirmation « RESTAURER » -> arrêt orchestrateur
                           et n8n -> pg_restore --clean en une transaction ->
                           redémarrage -> contrôle des comptages.
  Les volumes Docker ne sont jamais supprimés.
  .env n'est restauré que sur demande (-RestoreEnv), depuis env.dpapi (même
  utilisateur Windows) ; l'ancien .env est conservé en .env.bak-<date>.
#>
[CmdletBinding()]
param(
    [string]$Archive = '',
    [ValidateSet('test', 'production')][string]$Target = 'test',
    [switch]$RestoreEnv,
    [switch]$Force
)
$ErrorActionPreference = 'Stop'
Import-Module (Join-Path (Split-Path -Parent $MyInvocation.MyCommand.Path) 'lib/Common.psm1') -Force -DisableNameChecking
$root = Get-AiorgRoot
Set-Location $root
$cfg = Get-BackupConfig
$envMap = $cfg.Env
$logFile = Join-Path (Join-Path $cfg.Root 'logs') ("restore-{0}.log" -f (Get-Date -Format 'yyyyMM'))

if (-not $Archive) {
    $all = @()
    foreach ($t in 'daily', 'weekly', 'monthly', 'manual') {
        $d = Join-Path $cfg.Root $t
        if (Test-Path $d) { $all += @(Get-ChildItem $d -Filter 'aiorg-*.zip') }
    }
    $latest = @($all | Sort-Object Name -Descending | Select-Object -First 1)
    if ($latest.Count -eq 0) { Write-Fail 'Aucune archive trouvée'; exit 1 }
    $Archive = $latest[0].FullName
}
if (-not (Test-Path $Archive)) { Write-Fail "Archive introuvable : $Archive"; exit 1 }

if ($Target -eq 'test') {
    exit (Invoke-AiorgScript -Name 'verify-backup.ps1' -Arguments @('-Archive', $Archive, '-RestoreTest'))
}

# ---------------------------------------------------------------- production
Write-Step "Restauration EN PRODUCTION de $(Split-Path -Leaf $Archive)"
$vcode = Invoke-AiorgScript -Name 'verify-backup.ps1' -Arguments @('-Archive', $Archive, '-NoAlert')
if ($vcode -ne 0) { Write-Fail 'Archive invalide : restauration annulée'; exit 1 }
if (-not $Force) {
    $a = Read-Host 'Les bases aiorg et n8n actuelles seront remplacées (une sauvegarde préalable est faite). Tapez RESTAURER'
    if ($a -ne 'RESTAURER') { Write-Info2 'Annulé.'; exit 0 }
}
$bcode = Invoke-AiorgScript -Name 'backup.ps1' -Arguments @('-Mode', 'manual', '-Tag', 'pre-restore', '-NoAlert')
if ($bcode -ne 0) { Write-Fail 'Sauvegarde préalable en échec : restauration annulée'; exit 1 }

Add-Type -AssemblyName System.IO.Compression.FileSystem
$work = Join-Path ([IO.Path]::GetTempPath()) ("aiorg-restore-" + (Get-Date -Format 'yyyyMMddHHmmss'))
[System.IO.Compression.ZipFile]::ExtractToDirectory($Archive, $work)
$mf = Get-Content (Join-Path $work 'MANIFEST.json') -Raw -Encoding UTF8 | ConvertFrom-Json
Write-OpLog $logFile "restauration production depuis $Archive (créée $($mf.created))"
$exit = 0
try {
    Invoke-Compose -Arguments @('stop', 'orchestrator', 'n8n') | Out-Null
    $pgUser = $envMap['POSTGRES_USER']
    foreach ($pair in @(@($envMap['AIORG_DB_NAME'], $envMap['AIORG_DB_USER']), @($envMap['N8N_DB_NAME'], $envMap['N8N_DB_USER']))) {
        $db = $pair[0]; $owner = $pair[1]
        $dump = Join-Path $work "$db.dump"
        if (-not (Test-Path $dump)) { throw "dump absent pour $db" }
        Invoke-Compose -Arguments @('cp', $dump, "postgres:/tmp/$db.dump") -Quiet | Out-Null
        # Les extensions (vector) appartiennent au superutilisateur et restent en place :
        # elles sont exclues de la liste de restauration ; tout le reste est restauré
        # en une seule transaction, avec le rôle propriétaire de la base.
        Invoke-Compose -Arguments @('exec', '-T', 'postgres', 'sh', '-c',
            "pg_restore -l /tmp/$db.dump | sed '/ EXTENSION /s/^/;/' > /tmp/$db.list") -Quiet | Out-Null
        $r = Invoke-Compose -Arguments @('exec', '-T', 'postgres', 'pg_restore', '-U', $pgUser, '-d', $db, '-L', "/tmp/$db.list",
            '--clean', '--if-exists', '--no-owner', "--role=$owner", '--single-transaction', '--exit-on-error', "/tmp/$db.dump") -AllowFail
        Invoke-Compose -Arguments @('exec', '-T', 'postgres', 'rm', '-f', "/tmp/$db.dump", "/tmp/$db.list") -Quiet -AllowFail | Out-Null
        if ($r.Code -ne 0) { throw "pg_restore $db en échec (transaction annulée, base inchangée) : $($r.Output)" }
        Write-OpLog $logFile "base $db restaurée"
    }
    if ($RestoreEnv -and (Test-Path (Join-Path $work 'env.dpapi'))) {
        $bak = "$(Get-EnvPath).bak-$(Get-Date -Format yyyyMMddHHmmss)"
        Copy-Item (Get-EnvPath) $bak
        [IO.File]::WriteAllBytes((Get-EnvPath), (Unprotect-BytesDpapi ([IO.File]::ReadAllBytes((Join-Path $work 'env.dpapi')))))
        Protect-File (Get-EnvPath); Protect-File $bak
        Write-OpLog $logFile ".env restauré (ancien : $bak)"
    }
} catch {
    Write-OpLog $logFile "ÉCHEC restauration : $($_.Exception.Message)" 'ERROR'
    Send-OwnerAlert "Échec de la restauration de $(Split-Path -Leaf $Archive) : $($_.Exception.Message)" -Source 'restauration' | Out-Null
    $exit = 1
} finally {
    Invoke-Compose -Arguments @('start', 'orchestrator', 'n8n') | Out-Null
    Remove-Item $work -Recurse -Force -ErrorAction SilentlyContinue
}
if ($exit -eq 0 -and (Wait-HttpOk -Url 'http://127.0.0.1:8800/health' -TimeoutSec 180)) {
    $st = Invoke-Compose -Arguments @('exec', '-T', 'orchestrator', 'python', '-m', 'aiorg', 'stats') -Quiet -AllowFail
    Write-OpLog $logFile "état après restauration : $($st.Output.Trim())"
    Write-Ok 'Restauration terminée'
}
exit $exit
