<#
.SYNOPSIS
  Diagnostic complet (lecture seule) : système, Docker, Ollama, services,
  configuration, autotest. Produit reports\diagnose-<date>.md.
#>
[CmdletBinding()]
param([switch]$SelfTest, [int]$LogLines = 30)
$ErrorActionPreference = 'Stop'
Import-Module (Join-Path (Split-Path -Parent $MyInvocation.MyCommand.Path) 'lib/Common.psm1') -Force -DisableNameChecking
$root = Get-AiorgRoot
Set-Location $root

Write-Step 'Système'
$os = Get-CimInstance Win32_OperatingSystem
Add-Check 'Windows' 'INFO' "$($os.Caption) build $($os.BuildNumber)"
$freeRam = [math]::Round($os.FreePhysicalMemory / 1MB, 1)
$totRam = [math]::Round($os.TotalVisibleMemorySize / 1MB, 1)
Add-Check 'RAM libre' $(if ($freeRam -ge 8) { 'OK' } else { 'WARN' }) "$freeRam / $totRam Go"
$free = [math]::Round((Get-PSDrive ($root.Substring(0, 1))).Free / 1GB, 1)
Add-Check 'Disque libre' $(if ($free -ge 20) { 'OK' } else { 'WARN' }) "$free Go"

Write-Step 'Composants'
Add-Check 'Docker' $(if (Test-DockerReady) { 'OK' } else { 'FAIL' }) ''
$models = Get-OllamaModels
if ($null -eq $models) { Add-Check 'Ollama' 'FAIL' 'API injoignable' } else { Add-Check 'Ollama' 'OK' (($models -join ', ') -replace '^$', 'aucun modèle') }
Add-Check '.env' $(if (Test-Path (Get-EnvPath)) { 'OK' } else { 'FAIL' }) ''
$git = Invoke-Native -File 'git' -Arguments @('log', '-1', '--format=%h %cd %s', '--date=short') -Quiet -AllowFail
Add-Check 'Version' 'INFO' $git.Output
$dirty = (Invoke-Native -File 'git' -Arguments @('status', '--porcelain', '--untracked-files=no') -Quiet -AllowFail).Output
Add-Check 'Fichiers suivis modifiés' $(if ($dirty.Trim()) { 'WARN' } else { 'OK' }) $(if ($dirty.Trim()) { 'update.ps1 refusera de mettre à jour' } else { 'aucun' })

Write-Step 'Services'
if (Test-DockerReady) {
    $ps = Invoke-Compose -Arguments @('ps', '--format', '{{.Service}}: {{.Status}}') -Quiet -AllowFail
    Add-Check 'Conteneurs' 'INFO' ($ps.Output -replace "`n", ' · ')
    try {
        $h = Invoke-RestMethod -Uri 'http://127.0.0.1:8800/health' -TimeoutSec 5
        Add-Check 'Orchestrateur' $(if ($h.status -eq 'ok') { 'OK' } else { 'WARN' }) ($h | ConvertTo-Json -Compress)
        if ($h.killswitch) { Add-Check "Arrêt d'urgence" 'WARN' 'ACTIF (/resume pour reprendre)' }
    } catch { Add-Check 'Orchestrateur' 'FAIL' 'injoignable' }
    Add-Check 'n8n' $(if (Wait-HttpOk -Url 'http://127.0.0.1:5678/healthz' -TimeoutSec 5) { 'OK' } else { 'FAIL' }) ''
    $doc = Invoke-Compose -Arguments @('exec', '-T', 'orchestrator', 'python', '-m', 'aiorg', 'doctor') -Quiet -AllowFail
    Add-Check 'aiorg doctor' $(if ($doc.Code -eq 0) { 'OK' } else { 'WARN' }) ($doc.Output -replace "`n", ' · ')
    $av = Invoke-Compose -Arguments @('exec', '-T', 'orchestrator', 'python', '-m', 'aiorg', 'audit-verify') -Quiet -AllowFail
    Add-Check "Intégrité du journal d'audit" $(if ($av.Code -eq 0) { 'OK' } else { 'FAIL' }) $av.Output
    if ($SelfTest) {
        $st = Invoke-Compose -Arguments @('exec', '-T', 'orchestrator', 'python', '-m', 'aiorg', 'selftest', '--live') -AllowFail
        $bad = @($st.Output -split "`n" | Where-Object { $_ -match '^\s*\[!!\]' } | ForEach-Object { $_.Trim() })
        Add-Check 'Autotest' $(if ($st.Code -eq 0) { 'OK' } else { 'FAIL' }) ($bad -join ' ; ')
    }
    $logs = Invoke-Compose -Arguments @('logs', '--no-color', '--tail', "$LogLines", 'orchestrator') -Quiet -AllowFail
    $extra = @('## Derniers journaux orchestrateur', '```', $logs.Output, '```')
} else { $extra = @() }
$path = Save-CheckReport -Title 'Diagnostic AI Agent Infrastructure' -FileName "diagnose-$(Get-Date -Format yyyyMMdd-HHmmss).md" -Extra $extra
Write-Host "`nRapport : $path" -ForegroundColor Magenta
# Code de sortie non nul en cas d'échec (utilisable par une tâche planifiée ou un script appelant).
if (@(Get-CheckReport | Where-Object { $_.Status -eq 'FAIL' }).Count -gt 0) { exit 1 }
exit 0
