<#
.SYNOPSIS
  Installation complète d'AI Agent Infrastructure sur Windows 11.

.DESCRIPTION
  1. Vérifie Windows, PowerShell, ressources (RAM, CPU, disque, GPU), WSL2,
     Git, Docker Desktop, Ollama, modèles installés et ports.
  2. Propose (avec confirmation) l'installation des composants manquants via winget.
  3. Clone ou met à jour le dépôt dans C:\AI-Infrastructure.
  4. Crée .env (secrets générés localement, saisie masquée des jetons).
  5. Construit et démarre PostgreSQL+pgvector, n8n et l'orchestrateur.
  6. Importe et publie les workflows n8n.
  7. Vérifie Telegram, Ollama depuis Docker, lance l'autotest fonctionnel
     (communication inter-agents, mémoire, approbation), teste le redémarrage.
  8. Produit un rapport : reports\install-report-<date>.md

  Aucun modèle Ollama n'est téléchargé sans -PullModels explicite.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\scripts\install.ps1

.EXAMPLE
  .\scripts\install.ps1 -NonInteractive -PullModels "qwen3:8b,nomic-embed-text"
#>
[CmdletBinding()]
param(
    [string]$InstallPath = 'C:\AI-Infrastructure',
    [string]$RepoUrl = 'https://github.com/Amdjedd/N8n.git',
    [string]$Branch = 'claude/ai-agent-infrastructure-f4k8j8',
    [string]$PullModels = '',
    [switch]$NonInteractive,
    [switch]$AutoInstall,
    [switch]$SkipWorkflows,
    [switch]$SkipRestartTest,
    [switch]$SkipTasks
)

$ErrorActionPreference = 'Stop'
$scriptRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
Import-Module (Join-Path $scriptRoot 'lib/Common.psm1') -Force -DisableNameChecking

function Confirm-Action([string]$Question) {
    if ($NonInteractive) { return [bool]$AutoInstall }
    $a = Read-Host "$Question [o/N]"
    return ($a -match '^(o|oui|y|yes)$')
}

$started = Get-Date
Write-Host "AI Agent Infrastructure — installation" -ForegroundColor Magenta
Write-Host "Destination : $InstallPath`n"

# =====================================================================
Write-Step '1. Système'
# =====================================================================
$os = Get-CimInstance Win32_OperatingSystem
$build = [int]$os.BuildNumber
if ($build -ge 22000) { Add-Check 'Windows' 'OK' "$($os.Caption) build $build" }
else { Add-Check 'Windows' 'WARN' "$($os.Caption) build $build (Windows 11 attendu)" }
Add-Check 'PowerShell' 'INFO' "$($PSVersionTable.PSVersion) ($($PSVersionTable.PSEdition))"

$ramGb = [math]::Round((Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory / 1GB, 1)
if ($ramGb -ge 32) { Add-Check 'RAM' 'OK' "$ramGb Go" } else { Add-Check 'RAM' 'WARN' "$ramGb Go (32 Go+ recommandés)" }
$cpu = Get-CimInstance Win32_Processor | Select-Object -First 1
Add-Check 'CPU' 'INFO' "$($cpu.Name.Trim()) · $($cpu.NumberOfCores) cœurs / $($cpu.NumberOfLogicalProcessors) threads"
$gpus = @(Get-CimInstance Win32_VideoController | ForEach-Object { $_.Name })
Add-Check 'GPU' 'INFO' ($gpus -join ' ; ')
if ($gpus -match 'Arc') {
    Add-Check 'Accélération GPU' 'INFO' "Intel Arc détecté : prise en charge par Ollama via Vulkan à confirmer (ollama ps -> colonne PROCESSOR ; voir documentation/MODELS.md)"
}
$drive = (Split-Path -Qualifier $InstallPath).TrimEnd(':')
$free = [math]::Round((Get-PSDrive $drive).Free / 1GB, 1)
if ($free -ge 40) { Add-Check "Disque $drive" 'OK' "$free Go libres" } else { Add-Check "Disque $drive" 'WARN' "$free Go libres (40 Go+ recommandés)" }

$wsl = Invoke-Native -File 'wsl.exe' -Arguments @('--status') -Quiet -AllowFail
if ($wsl.Code -eq 0) { Add-Check 'WSL2' 'OK' 'disponible' } else { Add-Check 'WSL2' 'WARN' 'wsl --status en échec (Docker Desktop requiert WSL2)' }

# =====================================================================
Write-Step '2. Prérequis logiciels'
# =====================================================================
$hasWinget = Test-Command 'winget'
function Install-WithWinget([string]$Id, [string]$Label) {
    if (-not $hasWinget) { Add-Check $Label 'FAIL' "absent et winget indisponible : installer manuellement"; return $false }
    if (-not (Confirm-Action "$Label est absent. L'installer via winget ($Id) ?")) {
        Add-Check $Label 'FAIL' 'absent (installation refusée)'; return $false
    }
    Invoke-Native -File 'winget' -Arguments @('install', '--id', $Id, '-e', '--accept-source-agreements',
        '--accept-package-agreements') | Out-Null
    $env:Path = [Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' + [Environment]::GetEnvironmentVariable('Path', 'User')
    return $true
}

if (Test-Command 'git') { Add-Check 'Git' 'OK' ((Invoke-Native -File 'git' -Arguments @('--version') -Quiet).Output) }
elseif (Install-WithWinget 'Git.Git' 'Git') { Add-Check 'Git' 'OK' 'installé' }

if (-not (Test-Command 'docker')) {
    if (Install-WithWinget 'Docker.DockerDesktop' 'Docker Desktop') {
        Add-Check 'Docker Desktop' 'WARN' 'installé : redémarrez Windows puis relancez install.ps1'
        Save-CheckReport -Title 'Rapport d installation (interrompu)' -FileName "install-report-$(Get-Date -Format yyyyMMdd-HHmmss).md" | Out-Null
        exit 2
    }
}
if (Start-DockerDesktop) {
    $dv = (Invoke-Native -File 'docker' -Arguments @('version', '--format', '{{.Server.Version}}') -Quiet).Output
    Add-Check 'Docker Engine' 'OK' "v$dv"
    $cv = Invoke-Native -File 'docker' -Arguments @('compose', 'version', '--short') -Quiet -AllowFail
    if ($cv.Code -eq 0) { Add-Check 'Docker Compose' 'OK' "v$($cv.Output)" } else { Add-Check 'Docker Compose' 'FAIL' 'plugin compose absent' }
} else {
    Add-Check 'Docker Engine' 'FAIL' 'Docker Desktop ne répond pas (lancez-le puis relancez le script)'
}

$ollamaModels = $null
if (-not (Test-Command 'ollama') -and -not (Test-Path (Join-Path $env:LOCALAPPDATA 'Programs\Ollama'))) {
    Install-WithWinget 'Ollama.Ollama' 'Ollama' | Out-Null
}
if (Start-OllamaIfNeeded) {
    $ollamaModels = Get-OllamaModels
    $ver = Invoke-Native -File 'ollama' -Arguments @('--version') -Quiet -AllowFail
    Add-Check 'Ollama' 'OK' "$($ver.Output) · $(@($ollamaModels).Count) modèle(s)"
} else {
    Add-Check 'Ollama' 'FAIL' 'API http://127.0.0.1:11434 injoignable'
}

foreach ($p in 8800, 5678) {
    $st = Test-PortListening $p
    if (-not $st.InUse) { Add-Check "Port $p" 'OK' 'libre' }
    elseif ($st.Process -match 'docker|wslrelay|vpnkit|com\.docker') { Add-Check "Port $p" 'OK' "utilisé par Docker ($($st.Process)) : pile déjà active ?" }
    else { Add-Check "Port $p" 'FAIL' "occupé par $($st.Process)" }
}

if (@(Get-CheckReport | Where-Object { $_.Status -eq 'FAIL' -and $_.Name -match 'Git|Docker' }).Count -gt 0) {
    $path = Save-CheckReport -Title "Rapport d'installation (prérequis manquants)" -FileName "install-report-$(Get-Date -Format yyyyMMdd-HHmmss).md"
    Write-Fail "Prérequis bloquants manquants. Rapport : $path"
    exit 1
}

# =====================================================================
Write-Step '3. Récupération du projet'
# =====================================================================
$selfRoot = Get-AiorgRoot
if ((Resolve-Path $selfRoot).Path.TrimEnd('\') -ieq $InstallPath.TrimEnd('\')) {
    Add-Check 'Dépôt' 'OK' "exécution depuis $InstallPath"
} elseif (Test-Path (Join-Path $InstallPath '.git')) {
    Add-Check 'Dépôt' 'INFO' "déjà présent : mise à jour via update.ps1"
    & (Join-Path $InstallPath 'scripts\update.ps1') -NoRestart -SkipBackup
    & (Join-Path $InstallPath 'scripts\install.ps1') @PSBoundParameters
    exit $LASTEXITCODE
} else {
    Invoke-Native -File 'git' -Arguments @('clone', '--branch', $Branch, $RepoUrl, $InstallPath) | Out-Null
    Add-Check 'Dépôt' 'OK' "cloné ($Branch) dans $InstallPath"
    & (Join-Path $InstallPath 'scripts\install.ps1') @PSBoundParameters
    exit $LASTEXITCODE
}
Set-Location $InstallPath
$commit = (Invoke-Native -File 'git' -Arguments @('-C', $InstallPath, 'log', '-1', '--format=%h %s') -Quiet -AllowFail).Output
Add-Check 'Version' 'INFO' $commit
foreach ($doc in 'README.md', 'ARCHITECTURE.md', 'SECURITY.md', 'documentation\INSTALL_HP.md') {
    if (-not (Test-Path (Join-Path $InstallPath $doc))) { Add-Check "Fichier $doc" 'FAIL' 'manquant' }
}
foreach ($f in 'infrastructure\docker\docker-compose.yml', 'orchestrator\Dockerfile', 'config\models.yaml',
               'config\policy.yaml', 'agents\manager.yaml') {
    if (Test-Path (Join-Path $InstallPath $f)) { } else { Add-Check "Fichier $f" 'FAIL' 'manquant' }
}
Add-Check 'Fichiers du projet' 'OK' 'structure vérifiée'

# =====================================================================
Write-Step '4. Configuration (.env)'
# =====================================================================
$envPath = Get-EnvPath
$overrides = @{}
$current = Read-EnvFile $envPath
if (-not $NonInteractive) {
    if (-not $current.Contains('TELEGRAM_BOT_TOKEN') -or -not $current['TELEGRAM_BOT_TOKEN']) {
        Write-Host '  Telegram : jeton fourni par @BotFather (laisser vide pour plus tard).'
        $overrides['TELEGRAM_BOT_TOKEN'] = ConvertFrom-SecureToPlain (Read-Host '  TELEGRAM_BOT_TOKEN' -AsSecureString)
        if ($overrides['TELEGRAM_BOT_TOKEN']) {
            $overrides['TELEGRAM_ALLOWED_USER_IDS'] = Read-Host '  Votre identifiant numérique Telegram (via @userinfobot)'
        }
    }
    if (-not $current.Contains('ANTHROPIC_API_KEY') -or -not $current['ANTHROPIC_API_KEY']) {
        Write-Host '  Claude : clé API Anthropic (optionnelle ; vide = 100 % local via Ollama).'
        $overrides['ANTHROPIC_API_KEY'] = ConvertFrom-SecureToPlain (Read-Host '  ANTHROPIC_API_KEY' -AsSecureString)
    }
}
$added = Merge-EnvFile -ExamplePath (Join-Path $InstallPath '.env.example') -EnvPath $envPath -Overrides $overrides
$overrides.Clear()
Protect-File $envPath
Add-Check '.env' 'OK' "$(if ($added.Count) { "$($added.Count) variable(s) ajoutée(s)" } else { 'existant conservé' }) · ACL restreinte"
$envMap = Read-EnvFile $envPath
if (-not $envMap['ANTHROPIC_API_KEY']) { Add-Check 'Claude' 'INFO' 'non configuré : fonctionnement 100 % local' }
else { Add-Check 'Claude' 'OK' 'clé présente (non affichée)' }

# =====================================================================
Write-Step '5. Modèles Ollama'
# =====================================================================
$wanted = Get-ConfiguredOllamaModels
if ($null -ne $ollamaModels) {
    $installed = @($ollamaModels)
    $norm = $installed | ForEach-Object { if ($_ -notmatch ':') { "$_`:latest" } else { $_ } }
    $usable = @($wanted | Where-Object { $norm -contains $(if ($_ -notmatch ':') { "$_`:latest" } else { $_ }) })
    Add-Check 'Modèles installés' 'INFO' (($installed -join ', ') -replace '^$', 'aucun')
    if ($usable.Count -gt 0) { Add-Check 'Modèles utilisables par les profils' 'OK' ($usable -join ', ') }
    else { Add-Check 'Modèles utilisables par les profils' 'WARN' 'aucun modèle des profils installé (voir documentation\MODELS.md)' }
    if (-not ($norm -match '^nomic-embed-text')) {
        Add-Check 'Embeddings' 'WARN' 'nomic-embed-text absent : repli lexical (ollama pull nomic-embed-text, ~270 Mo)'
    }
    if ($PullModels) {
        foreach ($m in ($PullModels -split ',' | ForEach-Object { $_.Trim() } | Where-Object { $_ })) {
            if ($norm -contains $m) { Write-Info2 "$m déjà présent"; continue }
            Write-Info2 "Téléchargement demandé explicitement : $m"
            Invoke-Native -File 'ollama' -Arguments @('pull', $m) | Out-Null
            Add-Check "ollama pull $m" 'OK' 'téléchargé'
        }
    }
}

# =====================================================================
Write-Step '6. Déploiement Docker'
# =====================================================================
Invoke-Compose -Arguments @('build', '--pull') | Out-Null
Invoke-Compose -Arguments @('up', '-d') | Out-Null
$headers = Get-ApiHeaders
if (Wait-HttpOk -Url 'http://127.0.0.1:8800/health' -TimeoutSec 240) { Add-Check 'Orchestrateur' 'OK' 'http://127.0.0.1:8800/health' }
else { Add-Check 'Orchestrateur' 'FAIL' 'health KO (docker compose logs orchestrator)' }
if (Wait-HttpOk -Url 'http://127.0.0.1:5678/healthz' -TimeoutSec 240) { Add-Check 'n8n' 'OK' 'http://localhost:5678' }
else { Add-Check 'n8n' 'FAIL' 'healthz KO (docker compose logs n8n)' }
$ps = Invoke-Compose -Arguments @('ps', '--format', '{{.Service}}: {{.Status}}') -Quiet -AllowFail
Add-Check 'Conteneurs' 'INFO' ($ps.Output -replace "`n", ' · ')

# Ollama vu depuis Docker
$probe = Invoke-Compose -Arguments @('exec', '-T', 'orchestrator', 'python', '-c',
    "import urllib.request,json;print(len(json.load(urllib.request.urlopen('http://host.docker.internal:11434/api/tags',timeout=5))['models']))") -Quiet -AllowFail
if ($probe.Code -eq 0) { Add-Check 'Ollama depuis Docker' 'OK' "$($probe.Output.Trim()) modèle(s) visibles" }
else { Add-Check 'Ollama depuis Docker' 'FAIL' 'host.docker.internal:11434 injoignable : voir documentation\INSTALL_HP.md §Dépannage' }

# =====================================================================
Write-Step '7. Workflows n8n'
# =====================================================================
if (-not $SkipWorkflows) {
    $files = Get-ChildItem -Path (Join-Path $InstallPath 'workflows') -Recurse -Filter '*.json'
    foreach ($f in $files) {
        $rel = $f.FullName.Substring((Join-Path $InstallPath 'workflows').Length + 1) -replace '\\', '/'
        $r = Invoke-Compose -Arguments @('exec', '-T', 'n8n', 'n8n', 'import:workflow', "--input=/workflows/$rel") -Quiet -AllowFail
        $id = (Get-Content $f.FullName -Raw -Encoding UTF8 | ConvertFrom-Json).id
        $pub = Invoke-Compose -Arguments @('exec', '-T', 'n8n', 'n8n', 'publish:workflow', "--id=$id") -Quiet -AllowFail
        if ($r.Code -eq 0 -and $pub.Code -eq 0) { Add-Check "Workflow $($f.BaseName)" 'OK' 'importé et publié' }
        else { Add-Check "Workflow $($f.BaseName)" 'WARN' "import/publication à vérifier dans l'interface n8n" }
    }
    Invoke-Compose -Arguments @('restart', 'n8n') -Quiet | Out-Null
    Add-Check 'Compte n8n' 'INFO' 'créer le compte propriétaire à la première visite de http://localhost:5678'
}

# =====================================================================
Write-Step '8. Telegram'
# =====================================================================
if ($envMap['TELEGRAM_BOT_TOKEN']) {
    try {
        $me = Invoke-RestMethod -Uri "https://api.telegram.org/bot$($envMap['TELEGRAM_BOT_TOKEN'])/getMe" -TimeoutSec 15
        Add-Check 'Bot Telegram' 'OK' "@$($me.result.username) · envoyez /start puis /health au bot"
    } catch { Add-Check 'Bot Telegram' 'FAIL' 'jeton refusé par api.telegram.org' }
    if (-not $envMap['TELEGRAM_ALLOWED_USER_IDS']) { Add-Check 'Liste blanche Telegram' 'FAIL' 'TELEGRAM_ALLOWED_USER_IDS vide : bot désactivé' }
} else { Add-Check 'Bot Telegram' 'INFO' 'non configuré (renseigner TELEGRAM_* dans .env puis scripts\start.ps1)' }

# =====================================================================
Write-Step '9. Autotest fonctionnel'
# =====================================================================
$st = Invoke-Compose -Arguments @('exec', '-T', 'orchestrator', 'python', '-m', 'aiorg', 'selftest', '--live', '--json') -Quiet -AllowFail
$selftestJson = $null
try {
    $m = [regex]::Match($st.Output, '<<<AIORG_JSON(.*?)AIORG_JSON>>>', 'Singleline')
    if ($m.Success) { $selftestJson = $m.Groups[1].Value | ConvertFrom-Json }
} catch { }
if ($selftestJson) {
    foreach ($section in 'pipeline_simule', 'connectivite') {
        foreach ($prop in $selftestJson.$section.PSObject.Properties) {
            if ($prop.Value -is [pscustomobject] -and $prop.Value.PSObject.Properties['ok']) {
                $detail = ($prop.Value | ConvertTo-Json -Compress -Depth 4)
                Add-Check "Autotest $($prop.Name)" $(if ($prop.Value.ok) { 'OK' } else { 'FAIL' }) $detail
            }
        }
    }
} else { Add-Check 'Autotest' 'FAIL' 'sortie illisible (docker compose exec orchestrator python -m aiorg selftest)' }

# =====================================================================
Write-Step '10. Sauvegardes'
$bk = Get-BackupConfig
# Sous-scripts en processus enfant (Invoke-AiorgScript) : sinon leur réimport de Common.psm1
# viderait le rapport de cette installation.
$code = Invoke-AiorgScript -Name 'backup.ps1' -Arguments @('-Mode', 'manual', '-Tag', 'installation', '-NoAlert')
if ($code -eq 0) { Add-Check 'Sauvegarde initiale' 'OK' $bk.Root } else { Add-Check 'Sauvegarde initiale' 'FAIL' "voir $($bk.Root)\logs" }
$code = Invoke-AiorgScript -Name 'verify-backup.ps1' -Arguments @('-RestoreTest', '-NoAlert')
if ($code -eq 0) { Add-Check 'Test de restauration isolé' 'OK' 'comptages et chaîne d''audit conformes' } else { Add-Check 'Test de restauration isolé' 'FAIL' "voir $($bk.Root)\logs" }
if (-not $SkipTasks) {
    Invoke-AiorgScript -Name 'register-tasks.ps1' | Out-Null
    $t = @(Get-ScheduledTask -TaskPath '\AIORG\' -ErrorAction SilentlyContinue)
    Add-Check 'Tâches planifiées' $(if ($t.Count -ge 3) { 'OK' } else { 'FAIL' }) (($t | ForEach-Object { $_.TaskName }) -join ', ')
}

# =====================================================================
Write-Step '11. Redémarrage des services'
# =====================================================================
if (-not $SkipRestartTest) {
    Invoke-Compose -Arguments @('restart') -Quiet | Out-Null
    $okO = Wait-HttpOk -Url 'http://127.0.0.1:8800/health' -TimeoutSec 180
    $okN = Wait-HttpOk -Url 'http://127.0.0.1:5678/healthz' -TimeoutSec 180
    if ($okO -and $okN) { Add-Check 'Redémarrage' 'OK' 'services revenus (restart: unless-stopped)' }
    else { Add-Check 'Redémarrage' 'FAIL' "orchestrateur=$okO n8n=$okN" }
}
Add-Check 'Démarrage automatique' 'INFO' "Docker Desktop : Paramètres > General > « Start Docker Desktop when you sign in » ; Ollama démarre avec la session"

# =====================================================================
$elapsed = [math]::Round(((Get-Date) - $started).TotalMinutes, 1)
$next = @(
    '## Prochaines étapes',
    '- Ouvrir http://localhost:5678 et créer le compte propriétaire n8n.',
    '- Telegram : envoyer /start puis /health au bot.',
    '- Adapter config/policy.yaml (périmètre lab) dans config/local/policy.yaml.',
    "- Durée de l'installation : $elapsed min."
)
$path = Save-CheckReport -Title "Rapport d'installation — AI Agent Infrastructure" -FileName "install-report-$(Get-Date -Format yyyyMMdd-HHmmss).md" -Extra $next
$fails = @(Get-CheckReport | Where-Object { $_.Status -eq 'FAIL' }).Count
Write-Host "`nRapport : $path" -ForegroundColor Magenta
if ($fails -gt 0) { Write-Fail "$fails contrôle(s) en échec — voir le rapport."; exit 1 }
Write-Ok 'Installation terminée.'
exit 0
