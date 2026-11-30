<#
.SYNOPSIS
  Met à jour AI Agent Infrastructure depuis GitHub SANS écraser les données
  locales ni la configuration personnelle.

.DESCRIPTION
  Préservé : .env (valeurs), config\local\, data\, backups\, reports\,
  volumes Docker (PostgreSQL, n8n, journaux). Ces chemins sont exclus de Git.
  Étapes : sauvegarde -> contrôle des modifications locales -> git pull
  --ff-only -> ajout des NOUVELLES variables de .env.example dans .env ->
  reconstruction -> redémarrage -> réimport des workflows -> autotest.
  Si des fichiers suivis ont été modifiés localement, la mise à jour s'arrête
  (utiliser config\local\ pour personnaliser).

.EXAMPLE
  .\scripts\update.ps1
#>
[CmdletBinding()]
param(
    [string]$Branch = '',
    [switch]$SkipBackup,
    [switch]$NoRestart,
    [switch]$ImportWorkflows
)
$ErrorActionPreference = 'Stop'
$scriptRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
Import-Module (Join-Path $scriptRoot 'lib/Common.psm1') -Force -DisableNameChecking
$root = Get-AiorgRoot
Set-Location $root

Write-Step 'Mise à jour depuis GitHub'
if (-not $SkipBackup -and (Test-DockerReady)) {
    $bcode = Invoke-AiorgScript -Name 'backup.ps1' -Arguments @('-Mode', 'manual', '-Tag', 'pre-update')
    if ($bcode -ne 0) { throw 'Sauvegarde en échec : mise à jour annulée' }
}

$dirty = (Invoke-Native -File 'git' -Arguments @('status', '--porcelain', '--untracked-files=no') -Quiet).Output
if ($dirty.Trim()) {
    Write-Fail 'Fichiers suivis modifiés localement :'
    Write-Host $dirty
    Write-Host "Placez vos personnalisations dans config\local\ (non versionné), puis :`n  git stash   (mettre de côté)  ou  git checkout -- <fichier>  (abandonner)"
    exit 1
}
if (-not $Branch) { $Branch = (Invoke-Native -File 'git' -Arguments @('rev-parse', '--abbrev-ref', 'HEAD') -Quiet).Output.Trim() }
$before = (Invoke-Native -File 'git' -Arguments @('rev-parse', 'HEAD') -Quiet).Output.Trim()
Invoke-Native -File 'git' -Arguments @('fetch', 'origin', $Branch) | Out-Null
Invoke-Native -File 'git' -Arguments @('merge', '--ff-only', "origin/$Branch") | Out-Null
$after = (Invoke-Native -File 'git' -Arguments @('rev-parse', 'HEAD') -Quiet).Output.Trim()
if ($before -eq $after) { Write-Ok 'Déjà à jour.' }
else {
    Write-Ok "Mis à jour : $($before.Substring(0,7)) -> $($after.Substring(0,7))"
    Invoke-Native -File 'git' -Arguments @('log', '--oneline', "$before..$after") | Out-Null
}

$added = Merge-EnvFile -ExamplePath (Join-Path $root '.env.example') -EnvPath (Get-EnvPath)
Protect-File (Get-EnvPath)
if ($added.Count) { Write-Ok "Nouvelles variables ajoutées à .env : $($added -join ', ')" }

if ($NoRestart) { exit 0 }
if (-not (Start-DockerDesktop)) { Write-Fail 'Docker indisponible'; exit 1 }
Invoke-Compose -Arguments @('build', '--pull') | Out-Null
Invoke-Compose -Arguments @('up', '-d', '--remove-orphans') | Out-Null
if (-not (Wait-HttpOk -Url 'http://127.0.0.1:8800/health' -TimeoutSec 240)) { Write-Fail 'Orchestrateur KO après mise à jour'; exit 1 }
if ($ImportWorkflows -or ($before -ne $after -and (Invoke-Native -File 'git' -Arguments @('diff', '--name-only', $before, $after, '--', 'workflows') -Quiet).Output.Trim())) {
    foreach ($f in Get-ChildItem -Path (Join-Path $root 'workflows') -Recurse -Filter '*.json') {
        $rel = $f.FullName.Substring((Join-Path $root 'workflows').Length + 1) -replace '\\', '/'
        Invoke-Compose -Arguments @('exec', '-T', 'n8n', 'n8n', 'import:workflow', "--input=/workflows/$rel") -Quiet -AllowFail | Out-Null
    }
    Write-Ok 'Workflows n8n réimportés (vérifiez la publication dans l interface)'
}
$st = Invoke-Compose -Arguments @('exec', '-T', 'orchestrator', 'python', '-m', 'aiorg', 'selftest') -AllowFail
if ($st.Code -eq 0) { Write-Ok 'Autotest réussi' } else { Write-Warn2 'Autotest : voir la sortie ci-dessus' }
exit 0
