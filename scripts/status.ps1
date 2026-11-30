<#
.SYNOPSIS
  État synthétique de tous les composants (lecture seule, < 15 s).
#>
[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
Import-Module (Join-Path (Split-Path -Parent $MyInvocation.MyCommand.Path) 'lib/Common.psm1') -Force -DisableNameChecking
$root = Get-AiorgRoot
Set-Location $root
$cfg = Get-BackupConfig
$m = $cfg.Env

Write-Step 'AI Agent Infrastructure — état'
# Ollama
$models = Get-OllamaModels
if ($null -eq $models) { Add-Check 'Ollama' 'FAIL' 'API 127.0.0.1:11434 injoignable' }
else {
    $loaded = ''
    try { $ps = Invoke-RestMethod -Uri 'http://127.0.0.1:11434/api/ps' -TimeoutSec 5; $loaded = (@($ps.models | ForEach-Object { $_.name }) -join ', ') } catch { }
    Add-Check 'Ollama' 'OK' "$(@($models).Count) modèle(s) · chargés : $(if ($loaded) { $loaded } else { 'aucun' })"
}
# Docker et services
if (Test-DockerReady) {
    $svc = (Invoke-Compose -Arguments @('ps', '--format', '{{.Service}}={{.Status}}') -Quiet -AllowFail).Output -split "`n" | Where-Object { $_ }
    foreach ($s in 'postgres', 'orchestrator', 'n8n') {
        $line = @($svc | Where-Object { $_ -like "$s=*" }) | Select-Object -First 1
        if (-not $line) { Add-Check "Service $s" 'FAIL' 'absent ou arrêté' }
        elseif ($line -match 'healthy') { Add-Check "Service $s" 'OK' ($line -replace "^$s=", '') }
        else { Add-Check "Service $s" 'WARN' ($line -replace "^$s=", '') }
    }
} else { Add-Check 'Docker' 'FAIL' 'Docker Desktop arrêté' }
# Orchestrateur
try {
    $h = Invoke-RestMethod -Uri 'http://127.0.0.1:8800/health' -TimeoutSec 5
    $prov = (($h.providers.PSObject.Properties | ForEach-Object { "$($_.Name)=$(if ($_.Value) { 'OK' } else { 'KO' })" }) -join ' ')
    Add-Check 'Orchestrateur' $(if ($h.status -eq 'ok') { 'OK' } else { 'WARN' }) "base $($h.database) · fournisseurs $prov · agents actifs $($h.agents_enabled)"
    if ($h.killswitch) { Add-Check "Arrêt d'urgence" 'WARN' 'ACTIF' }
    $s = Invoke-RestMethod -Uri 'http://127.0.0.1:8800/status' -Headers (Get-ApiHeaders) -TimeoutSec 5
    Add-Check 'Missions / approbations' 'INFO' "$(@($s.missions).Count) récentes · $($s.pending_approvals) approbation(s) en attente · dépensé aujourd'hui $($s.health.spent_today_usd) / $($s.health.daily_budget_usd) USD"
} catch { Add-Check 'Orchestrateur' 'FAIL' 'http://127.0.0.1:8800 injoignable' }
Add-Check 'n8n' $(if (Wait-HttpOk -Url 'http://127.0.0.1:5678/healthz' -TimeoutSec 3) { 'OK' } else { 'FAIL' }) 'http://localhost:5678'
# Configuration
Add-Check 'Telegram' $(if ($m['TELEGRAM_BOT_TOKEN'] -and $m['TELEGRAM_ALLOWED_USER_IDS']) { 'OK' } else { 'WARN' }) $(if ($m['TELEGRAM_BOT_TOKEN']) { 'configuré' } else { 'jeton absent (.env)' })
Add-Check 'Claude' $(if ($m['ANTHROPIC_API_KEY']) { 'OK' } else { 'INFO' }) $(if ($m['ANTHROPIC_API_KEY']) { 'clé présente' } else { 'non configuré : 100 % local' })
# Sauvegardes
$last = Join-Path (Join-Path $cfg.Root 'logs') 'last-success.json'
$fail = Join-Path (Join-Path $cfg.Root 'logs') 'LAST_FAILURE.txt'
# -Encoding UTF8 : fichiers écrits en UTF-8 sans BOM, que PowerShell 5.1 lirait en ANSI (accents corrompus).
if (Test-Path $fail) { Add-Check 'Sauvegardes' 'FAIL' ((Get-Content $fail -Raw -Encoding UTF8) -replace "`n", ' ') }
elseif (Test-Path $last) {
    $j = Get-Content $last -Raw -Encoding UTF8 | ConvertFrom-Json
    $age = [math]::Round(((Get-Date) - [datetime]$j.time).TotalHours, 1)
    Add-Check 'Sauvegardes' $(if ($age -le 26) { 'OK' } else { 'WARN' }) "dernière il y a $age h ($([IO.Path]::GetFileName($j.archive)), $($j.size_mb) Mo)"
} else { Add-Check 'Sauvegardes' 'WARN' "aucune sauvegarde dans $($cfg.Root)" }
$rt = Join-Path (Join-Path $cfg.Root 'logs') 'last-restore-test.json'
if (Test-Path $rt) { $j = Get-Content $rt -Raw -Encoding UTF8 | ConvertFrom-Json; Add-Check 'Test de restauration' $(if ($j.ok) { 'OK' } else { 'FAIL' }) "$($j.time) · $($j.archive)" }
if (Test-IsWindows) {
    $tasks = @(Get-ScheduledTask -TaskPath '\AIORG\' -ErrorAction SilentlyContinue)
    Add-Check 'Tâches planifiées' $(if ($tasks.Count -ge 3) { 'OK' } else { 'WARN' }) (($tasks | ForEach-Object { "$($_.TaskName)=$($_.State)" }) -join ' ')
    if (Test-AiorgEventSource) { Add-Check 'Alertes Windows' 'OK' 'source AIORG enregistrée (journal Application, ID 901)' }
    else { Add-Check 'Alertes Windows' 'WARN' "source AIORG absente : $(Get-EventSourceHint)" }
}
# Git
$b = (Invoke-Native -File 'git' -Arguments @('status', '-sb') -Quiet -AllowFail).Output -split "`n" | Select-Object -First 1
Add-Check 'Git' 'INFO' $b
