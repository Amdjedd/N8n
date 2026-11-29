<#
.SYNOPSIS
  Démarre Ollama (natif), Docker Desktop et la pile AI Agent Infrastructure.
#>
[CmdletBinding()]
param([switch]$Tunnel, [switch]$Log)
$ErrorActionPreference = 'Stop'
Import-Module (Join-Path (Split-Path -Parent $MyInvocation.MyCommand.Path) 'lib/Common.psm1') -Force -DisableNameChecking
Set-Location (Get-AiorgRoot)
if ($Log) {
    $logDir = Join-Path (Get-BackupConfig).Root 'logs'
    if (-not (Test-Path $logDir)) { New-Item -ItemType Directory -Path $logDir -Force | Out-Null }
    Start-Transcript -Path (Join-Path $logDir 'start.log') -Append | Out-Null
}
if (-not (Test-Path (Get-EnvPath))) { Write-Fail '.env absent : lancez scripts\install.ps1'; exit 1 }

Write-Step 'Ollama'
if (Start-OllamaIfNeeded) { Write-Ok "Ollama actif ($(@(Get-OllamaModels).Count) modèle(s))" } else { Write-Warn2 'Ollama injoignable : seuls les modèles cloud seront utilisables' }

Write-Step 'Docker'
if (-not (Start-DockerDesktop)) { Write-Fail 'Docker Desktop ne démarre pas'; exit 1 }
$args2 = @('up', '-d')
if ($Tunnel) { $args2 = @('--profile', 'tunnel') + $args2 }
Invoke-Compose -Arguments $args2 | Out-Null

Write-Step 'Santé des services'
if (Wait-HttpOk -Url 'http://127.0.0.1:8800/health' -TimeoutSec 180) { Write-Ok 'Orchestrateur : http://127.0.0.1:8800' } else { Write-Fail 'Orchestrateur KO' }
if (Wait-HttpOk -Url 'http://127.0.0.1:5678/healthz' -TimeoutSec 180) { Write-Ok 'n8n : http://localhost:5678' } else { Write-Fail 'n8n KO' }
Invoke-Compose -Arguments @('ps') | Out-Null
if ($Log) { Stop-Transcript | Out-Null }
