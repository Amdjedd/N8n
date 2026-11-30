<#
.SYNOPSIS
  Sauvegarde complète et cohérente d'AI Agent Infrastructure, avec rotation
  quotidienne / hebdomadaire / mensuelle (GFS), vérification et alerte.

.DESCRIPTION
  Contenu de chaque archive :
    - aiorg.dump, n8n.dump : pg_dump -Fc (instantané MVCC cohérent, AUCUNE
      copie à chaud de fichiers de base) ; globals.sql (rôles) ;
    - n8n-workflow.json, n8n-credentials.json (export n8n ; les identifiants
      restent chiffrés par N8N_ENCRYPTION_KEY) ;
    - agents/*.yaml (registre, y compris agents créés dynamiquement) ;
    - orchestrator-data/ (journal d'audit JSONL) ; config-local/ ;
    - env.dpapi : .env chiffré DPAPI (utilisateur Windows courant) si
      AIORG_BACKUP_ENV_MODE=dpapi — indispensable pour relire les identifiants n8n ;
    - MANIFEST.json : comptages de contrôle, empreintes SHA-256, versions.

  Emplacement (hors dépôt Git) : AIORG_BACKUP_ROOT (défaut C:\AI-Backups)
    daily\ weekly\ monthly\ manual\ logs\
  Rétention : AIORG_BACKUP_KEEP_DAILY/WEEKLY/MONTHLY (7/4/6).
  Copie externe : AIORG_BACKUP_SECONDARY (disque externe, partage réseau).
  En cas d'échec : journal, logs\LAST_FAILURE.txt, alerte Telegram (via
  l'orchestrateur ou directement), journal d'événements Windows.

.EXAMPLE
  .\scripts\backup.ps1                 # mode auto (quotidien + promotions GFS)
  .\scripts\backup.ps1 -Mode manual -Tag avant-maj
#>
[CmdletBinding()]
param(
    [ValidateSet('auto', 'manual')][string]$Mode = 'auto',
    [string]$Tag = '',
    [switch]$NoVerify,
    [switch]$NoAlert
)
$ErrorActionPreference = 'Stop'
Import-Module (Join-Path (Split-Path -Parent $MyInvocation.MyCommand.Path) 'lib/Common.psm1') -Force -DisableNameChecking
$root = Get-AiorgRoot
Set-Location $root
$cfg = Get-BackupConfig
$envMap = $cfg.Env
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$logFile = Join-Path (Join-Path $cfg.Root 'logs') ("backup-{0}.log" -f (Get-Date -Format 'yyyyMM'))
foreach ($d in 'daily', 'weekly', 'monthly', 'manual', 'logs') {
    $p = Join-Path $cfg.Root $d
    if (-not (Test-Path $p)) { New-Item -ItemType Directory -Path $p -Force | Out-Null }
}
$lock = Join-Path $cfg.Root 'backup.lock'
$work = Join-Path $cfg.Root "tmp-$stamp"

function Get-ArchiveDate([string]$Name) {
    if ($Name -match 'aiorg-(\d{8})-(\d{6})') { return [datetime]::ParseExact("$($Matches[1])$($Matches[2])", 'yyyyMMddHHmmss', $null) }
    return $null
}

function Invoke-Rotation([string]$Dir, [int]$Keep) {
    $files = @(Get-ChildItem -Path $Dir -Filter 'aiorg-*.zip' -ErrorAction SilentlyContinue | Sort-Object Name -Descending)
    foreach ($f in ($files | Select-Object -Skip $Keep)) {
        Remove-Item $f.FullName -Force
        Remove-Item "$($f.FullName).sha256" -Force -ErrorAction SilentlyContinue
        Write-OpLog $logFile "rotation : $($f.Name) supprimée de $Dir"
    }
}

function Copy-Verified([string]$Source, [string]$DestDir) {
    if (-not (Test-Path $DestDir)) { New-Item -ItemType Directory -Path $DestDir -Force | Out-Null }
    $dest = Join-Path $DestDir (Split-Path -Leaf $Source)
    Copy-Item $Source $dest -Force
    Copy-Item "$Source.sha256" "$dest.sha256" -Force
    if ((Get-Sha256 $dest) -ne (Get-Sha256 $Source)) { throw "copie altérée : $dest" }
    return $dest
}

$exit = 1
try {
    if (Test-Path $lock) {
        $age = ((Get-Date) - (Get-Item $lock).LastWriteTime).TotalHours
        if ($age -lt 3) { throw "une sauvegarde est déjà en cours ($lock)" }
        Remove-Item $lock -Force
    }
    Set-Content -Path $lock -Value $PID
    Write-Step "Sauvegarde $stamp ($Mode)"
    Write-OpLog $logFile "début sauvegarde $stamp mode=$Mode tag=$Tag"
    if (-not (Test-DockerReady)) { throw 'Docker indisponible' }
    $running = (Invoke-Compose -Arguments @('ps', '--status', 'running', '--services') -Quiet -AllowFail).Output
    if ($running -notmatch 'postgres') { throw 'le service postgres ne tourne pas' }
    New-Item -ItemType Directory -Path $work -Force | Out-Null
    $pgUser = $envMap['POSTGRES_USER']
    $manifest = [ordered]@{ format = 1; created = (Get-Date).ToString('o'); host = $env:COMPUTERNAME; mode = $Mode; tag = $Tag }

    # 1. Comptages de contrôle AVANT le dump (la restauration doit contenir au moins autant)
    if ($running -match 'orchestrator') {
        $st = Invoke-Compose -Arguments @('exec', '-T', 'orchestrator', 'python', '-m', 'aiorg', 'stats') -Quiet -AllowFail
        $line = @($st.Output -split "`n" | Where-Object { $_.Trim().StartsWith('{') }) | Select-Object -Last 1
        if ($line) { $manifest.stats = $line | ConvertFrom-Json } else { Write-OpLog $logFile 'statistiques orchestrateur indisponibles' 'WARN' }
    }
    $wfCount = (Invoke-Compose -Arguments @('exec', '-T', 'postgres', 'psql', '-U', $pgUser, '-d', $envMap['N8N_DB_NAME'],
        '-At', '-c', 'SELECT count(*) FROM workflow_entity') -Quiet -AllowFail).Output.Trim()
    if ($wfCount -match '^\d+$') { $manifest.n8n_workflows = [int]$wfCount }

    # 2. Bases PostgreSQL : pg_dump dans le conteneur, copie hors conteneur (aucun pipe binaire)
    foreach ($db in @($envMap['AIORG_DB_NAME'], $envMap['N8N_DB_NAME'])) {
        Invoke-Compose -Arguments @('exec', '-T', 'postgres', 'pg_dump', '-U', $pgUser, '-d', $db, '-Fc', '-Z', '6',
            '-f', "/tmp/$db.dump") -Quiet | Out-Null
        Invoke-Compose -Arguments @('cp', "postgres:/tmp/$db.dump", (Join-Path $work "$db.dump")) -Quiet | Out-Null
        Invoke-Compose -Arguments @('exec', '-T', 'postgres', 'rm', '-f', "/tmp/$db.dump") -Quiet -AllowFail | Out-Null
        Write-OpLog $logFile "base $db : dump OK"
    }
    Invoke-Compose -Arguments @('exec', '-T', 'postgres', 'pg_dumpall', '-U', $pgUser, '--globals-only', '-f', '/tmp/globals.sql') -Quiet | Out-Null
    Invoke-Compose -Arguments @('cp', 'postgres:/tmp/globals.sql', (Join-Path $work 'globals.sql')) -Quiet | Out-Null
    Invoke-Compose -Arguments @('exec', '-T', 'postgres', 'rm', '-f', '/tmp/globals.sql') -Quiet -AllowFail | Out-Null

    # 3. n8n : export des workflows et des identifiants (restent chiffrés)
    if ($running -match 'n8n') {
        foreach ($kind in 'workflow', 'credentials') {
            $r = Invoke-Compose -Arguments @('exec', '-T', 'n8n', 'n8n', "export:$kind", '--all', "--output=/tmp/aiorg-$kind.json") -Quiet -AllowFail
            if ($r.Code -eq 0) {
                Invoke-Compose -Arguments @('cp', "n8n:/tmp/aiorg-$kind.json", (Join-Path $work "n8n-$kind.json")) -Quiet | Out-Null
                Invoke-Compose -Arguments @('exec', '-T', 'n8n', 'rm', '-f', "/tmp/aiorg-$kind.json") -Quiet -AllowFail | Out-Null
            } elseif ($r.Output -notmatch 'No (workflows|credentials) found') {
                Write-OpLog $logFile "export n8n $kind : $($r.Output)" 'WARN'
            }
        }
    }

    # 4. Orchestrateur : agents (YAML lisibles) et journal d'audit
    if ($running -match 'orchestrator') {
        # /tmp du conteneur est un tmpfs (illisible par docker cp) : export dans le volume de données
        Invoke-Compose -Arguments @('exec', '-T', 'orchestrator', 'python', '-m', 'aiorg', 'agents', 'export-all', '/app/data/.agents-export') -Quiet | Out-Null
        Invoke-Compose -Arguments @('cp', 'orchestrator:/app/data/.agents-export', (Join-Path $work 'agents')) -Quiet | Out-Null
        Invoke-Compose -Arguments @('exec', '-T', 'orchestrator', 'rm', '-rf', '/app/data/.agents-export') -Quiet -AllowFail | Out-Null
        Invoke-Compose -Arguments @('cp', 'orchestrator:/app/data/logs', (Join-Path $work 'orchestrator-data')) -Quiet -AllowFail | Out-Null
    }

    # 5. Configuration locale et secrets
    $local = Join-Path $root 'config/local'
    if (Test-Path $local) { Copy-Item $local (Join-Path $work 'config-local') -Recurse }
    if ($cfg.Secrets -eq 'dpapi') {
        if (Test-IsWindows) {
            $blob = Protect-BytesDpapi ([IO.File]::ReadAllBytes((Get-EnvPath)))
            [IO.File]::WriteAllBytes((Join-Path $work 'env.dpapi'), $blob)
            $manifest.secrets = 'dpapi-currentuser'
        } else { Write-OpLog $logFile 'DPAPI indisponible hors Windows : .env non inclus' 'WARN'; $manifest.secrets = 'none' }
    } else { $manifest.secrets = 'none' }

    # 6. Manifeste (empreinte de chaque fichier)
    $manifest.git_commit = (Invoke-Native -File 'git' -Arguments @('-C', $root, 'rev-parse', 'HEAD') -Quiet -AllowFail).Output.Trim()
    # « compose images --format » n'accepte que table|json (pas de gabarit Go).
    $manifest.images = @()
    $img = Invoke-Compose -Arguments @('images', '--format', 'json') -Quiet -AllowFail
    if ($img.Code -eq 0 -and $img.Output.Trim()) {
        try {
            $imgJson = ConvertFrom-Json $img.Output   # affectation d'abord (tableau JSON sous PowerShell 5.1)
            $manifest.images = @(@($imgJson) | ForEach-Object { "$($_.Repository):$($_.Tag)" } | Sort-Object -Unique)
        } catch { Write-OpLog $logFile "liste des images illisible : $($_.Exception.Message)" 'WARN' }
    }
    $files = @()
    foreach ($f in Get-ChildItem -Path $work -Recurse -File) {
        $rel = $f.FullName.Substring($work.Length + 1) -replace '\\', '/'
        $files += [ordered]@{ path = $rel; size = $f.Length; sha256 = (Get-Sha256 $f.FullName) }
    }
    $manifest.files = $files
    Write-Utf8NoBom -Path (Join-Path $work 'MANIFEST.json') -Text ($manifest | ConvertTo-Json -Depth 6)

    # 7. Archive + empreinte
    $suffix = $(if ($Tag) { '-' + ($Tag -replace '[^A-Za-z0-9_-]', '') } else { '' })
    $tierDir = Join-Path $cfg.Root $(if ($Mode -eq 'manual') { 'manual' } else { 'daily' })
    $zip = Join-Path $tierDir "aiorg-$stamp$suffix.zip"
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [System.IO.Compression.ZipFile]::CreateFromDirectory($work, $zip, [System.IO.Compression.CompressionLevel]::Optimal, $false)
    $hash = Get-Sha256 $zip
    Write-Utf8NoBom -Path "$zip.sha256" -Text "$hash  $(Split-Path -Leaf $zip)`n"
    Protect-File $zip
    $sizeMb = [math]::Round((Get-Item $zip).Length / 1MB, 2)
    Write-OpLog $logFile "archive $zip ($sizeMb Mo, sha256 $hash)"

    # 8. Vérification immédiate (intégrité + lisibilité des dumps)
    if (-not $NoVerify) {
        $vcode = Invoke-AiorgScript -Name 'verify-backup.ps1' -Arguments @('-Archive', $zip, '-NoAlert')
        if ($vcode -ne 0) { throw "vérification de $zip en échec" }
    }

    # 9. Promotions GFS et rotation
    $created = @($zip)
    if ($Mode -eq 'auto') {
        $now = Get-Date
        $weekly = @(Get-ChildItem (Join-Path $cfg.Root 'weekly') -Filter 'aiorg-*.zip' | Sort-Object Name -Descending | Select-Object -First 1)
        $lastW = $(if ($weekly.Count -gt 0) { Get-ArchiveDate $weekly[0].Name } else { $null })
        if (-not $lastW -or ($now - $lastW).TotalDays -ge 6.5) {
            $created += Copy-Verified $zip (Join-Path $cfg.Root 'weekly'); Write-OpLog $logFile 'promotion hebdomadaire'
        }
        $monthKey = $now.ToString('yyyyMM')
        if (-not (Get-ChildItem (Join-Path $cfg.Root 'monthly') -Filter "aiorg-$monthKey*.zip")) {
            $created += Copy-Verified $zip (Join-Path $cfg.Root 'monthly'); Write-OpLog $logFile 'promotion mensuelle'
        }
        Invoke-Rotation (Join-Path $cfg.Root 'daily') $cfg.KeepDaily
        Invoke-Rotation (Join-Path $cfg.Root 'weekly') $cfg.KeepWeekly
        Invoke-Rotation (Join-Path $cfg.Root 'monthly') $cfg.KeepMonthly
    } else {
        Invoke-Rotation (Join-Path $cfg.Root 'manual') 10
    }

    # 10. Seconde destination (copie externe), même rétention
    if ($cfg.Secondary) {
        try {
            foreach ($c in $created) {
                $tier = Split-Path -Leaf (Split-Path -Parent $c)
                Copy-Verified $c (Join-Path $cfg.Secondary $tier) | Out-Null
            }
            foreach ($t in @(@('daily', $cfg.KeepDaily), @('weekly', $cfg.KeepWeekly), @('monthly', $cfg.KeepMonthly), @('manual', 10))) {
                $dir = Join-Path $cfg.Secondary $t[0]
                if (Test-Path $dir) { Invoke-Rotation $dir $t[1] }
            }
            Write-OpLog $logFile "copie externe OK : $($cfg.Secondary)"
        } catch {
            Write-OpLog $logFile "copie externe en échec ($($cfg.Secondary)) : $($_.Exception.Message)" 'WARN'
            if (-not $NoAlert) { Send-OwnerAlert "Sauvegarde locale OK mais copie externe en échec : $($_.Exception.Message)" | Out-Null }
        }
    }

    $status = [ordered]@{ time = (Get-Date).ToString('o'); archive = $zip; sha256 = $hash; size_mb = $sizeMb; mode = $Mode }
    Write-Utf8NoBom -Path (Join-Path (Join-Path $cfg.Root 'logs') 'last-success.json') -Text ($status | ConvertTo-Json)
    Remove-Item (Join-Path (Join-Path $cfg.Root 'logs') 'LAST_FAILURE.txt') -ErrorAction SilentlyContinue
    Write-OpLog $logFile "fin sauvegarde $stamp : SUCCÈS"
    Write-Ok "Sauvegarde : $zip"
    Send-SupervisionHeartbeat -Component backup -Ok $true -Detail "$(Split-Path -Leaf $zip) · $sizeMb Mo · $Mode" | Out-Null
    $exit = 0
} catch {
    $msg = $_.Exception.Message
    Write-OpLog $logFile "ÉCHEC sauvegarde $stamp : $msg" 'ERROR'
    Write-Utf8NoBom -Path (Join-Path (Join-Path $cfg.Root 'logs') 'LAST_FAILURE.txt') -Text "$(Get-Date -Format o)`n$msg`n"
    if (-not $NoAlert) { Send-OwnerAlert "ÉCHEC de la sauvegarde $stamp : $msg" | Out-Null }
    Send-SupervisionHeartbeat -Component backup -Ok $false -Detail "$stamp : $msg" | Out-Null
    $exit = 1
} finally {
    Remove-Item $work -Recurse -Force -ErrorAction SilentlyContinue
    Remove-Item $lock -Force -ErrorAction SilentlyContinue
}
exit $exit
