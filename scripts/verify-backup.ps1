<#
.SYNOPSIS
  Vérifie l'intégrité et la restaurabilité des sauvegardes.

.DESCRIPTION
  Contrôles rapides (par défaut) :
    1. empreinte SHA-256 de l'archive (.sha256) ;
    2. empreinte de chaque fichier selon MANIFEST.json ;
    3. lisibilité des dumps PostgreSQL (pg_restore --list dans un conteneur
       jetable, sans accès à la base de production) ;
    4. cohérence de l'export n8n.
  -RestoreTest : restauration COMPLÈTE dans un environnement isolé et
  éphémère (réseau et conteneur PostgreSQL dédiés, nommés aiorg-restoretest-*),
  comparaison des comptages au manifeste, vérification de la chaîne d'audit
  par l'image de l'orchestrateur, puis suppression de cet environnement.
  La pile de production (projet compose « aiorg », volumes) n'est jamais touchée.

.EXAMPLE
  .\scripts\verify-backup.ps1                       # dernière archive
  .\scripts\verify-backup.ps1 -All                  # toutes les archives
  .\scripts\verify-backup.ps1 -RestoreTest          # dernière archive + restauration de test
#>
[CmdletBinding()]
param(
    [string]$Archive = '',
    [switch]$All,
    [switch]$RestoreTest,
    [switch]$NoAlert
)
$ErrorActionPreference = 'Stop'
Import-Module (Join-Path (Split-Path -Parent $MyInvocation.MyCommand.Path) 'lib/Common.psm1') -Force -DisableNameChecking
$root = Get-AiorgRoot
$cfg = Get-BackupConfig
$logFile = Join-Path (Join-Path $cfg.Root 'logs') ("verify-{0}.log" -f (Get-Date -Format 'yyyyMM'))
Add-Type -AssemblyName System.IO.Compression.FileSystem

function Get-AllArchives {
    $items = @()
    foreach ($t in 'daily', 'weekly', 'monthly', 'manual') {
        $d = Join-Path $cfg.Root $t
        if (Test-Path $d) { $items += @(Get-ChildItem $d -Filter 'aiorg-*.zip') }
    }
    return @($items | Sort-Object Name -Descending)
}

function Test-Archive([string]$Path, [bool]$DoRestore) {
    $name = Split-Path -Leaf $Path
    $problems = New-Object System.Collections.Generic.List[string]
    $tmp = Join-Path ([IO.Path]::GetTempPath()) ("aiorg-verify-" + [guid]::NewGuid().ToString('N').Substring(0, 8))
    try {
        # 1. Empreinte de l'archive
        $side = "$Path.sha256"
        if (Test-Path $side) {
            $expected = ((Get-Content $side -Raw) -split '\s+')[0].Trim().ToLowerInvariant()
            if ((Get-Sha256 $Path) -ne $expected) { $problems.Add('empreinte SHA-256 de l''archive invalide') }
        } else { $problems.Add('fichier .sha256 absent') }

        # 2. Extraction + manifeste
        [System.IO.Compression.ZipFile]::ExtractToDirectory($Path, $tmp)
        $mfPath = Join-Path $tmp 'MANIFEST.json'
        if (-not (Test-Path $mfPath)) { throw 'MANIFEST.json absent' }
        $mf = Get-Content $mfPath -Raw -Encoding UTF8 | ConvertFrom-Json
        foreach ($f in $mf.files) {
            $fp = Join-Path $tmp $f.path
            if (-not (Test-Path $fp)) { $problems.Add("fichier manquant : $($f.path)"); continue }
            if ((Get-Sha256 $fp) -ne $f.sha256) { $problems.Add("empreinte invalide : $($f.path)") }
        }
        $dumps = @(Get-ChildItem $tmp -Filter '*.dump')
        if ($dumps.Count -lt 2) { $problems.Add("dumps PostgreSQL attendus : 2, trouvés : $($dumps.Count)") }

        # 3. Lisibilité des dumps (conteneur jetable, lecture seule)
        foreach ($d in $dumps) {
            $r = Invoke-Docker -Arguments @('run', '--rm', '--network', 'none', '-v', "${tmp}:/b:ro", $cfg.PostgresImage,
                'pg_restore', '--list', "/b/$($d.Name)") -Quiet -AllowFail
            if ($r.Code -ne 0 -or $r.Output -notmatch 'TABLE DATA') { $problems.Add("dump illisible : $($d.Name)") }
        }

        # 4. Export n8n
        $wf = Join-Path $tmp 'n8n-workflow.json'
        if (Test-Path $wf) {
            # Affectation d'abord : sous PowerShell 5.1, ConvertFrom-Json émet un tableau JSON
            # comme UN seul objet dans le pipeline (@(... | ConvertFrom-Json).Count vaudrait 1).
            $wfJson = ConvertFrom-Json (Get-Content $wf -Raw -Encoding UTF8)
            $n = @($wfJson).Count
            if ($mf.PSObject.Properties['n8n_workflows'] -and $n -lt $mf.n8n_workflows) {
                $problems.Add("export n8n : $n workflow(s) < $($mf.n8n_workflows) attendus")
            }
        }

        # 5. Restauration de test isolée
        $restore = $null
        if ($DoRestore -and $problems.Count -eq 0) { $restore = Invoke-RestoreTest $tmp $mf $problems }
        return [pscustomobject]@{ Archive = $name; Ok = ($problems.Count -eq 0); Problems = @($problems); Restore = $restore }
    } catch {
        $problems.Add($_.Exception.Message)
        return [pscustomobject]@{ Archive = $name; Ok = $false; Problems = @($problems); Restore = $null }
    } finally {
        Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue
    }
}

function Invoke-RestoreTest([string]$Dir, $Mf, $Problems) {
    $id = [guid]::NewGuid().ToString('N').Substring(0, 8)
    $net = "aiorg-restoretest-$id"
    $pg = "aiorg-restoretest-pg-$id"
    $pw = New-Secret 16
    $env2 = $cfg.Env
    $result = [ordered]@{ environment = $pg; counts = [ordered]@{}; audit_verify = $null }
    try {
        Write-Info2 "Restauration de test isolée : $pg"
        Invoke-Docker -Arguments @('network', 'create', '--label', 'aiorg.restoretest=1', $net) -Quiet | Out-Null
        Invoke-Docker -Arguments @('run', '-d', '--name', $pg, '--label', 'aiorg.restoretest=1', '--network', $net,
            '-e', "POSTGRES_PASSWORD=$pw", '-v', "${Dir}:/b:ro", $cfg.PostgresImage) -Quiet | Out-Null
        $ready = $false
        for ($i = 0; $i -lt 60; $i++) {
            Start-Sleep -Seconds 2
            $r = Invoke-Docker -Arguments @('exec', $pg, 'pg_isready', '-U', 'postgres') -Quiet -AllowFail
            if ($r.Code -eq 0) {
                $q = Invoke-Docker -Arguments @('exec', $pg, 'psql', '-U', 'postgres', '-At', '-c', 'SELECT 1') -Quiet -AllowFail
                if ($q.Code -eq 0) { $ready = $true; break }
            }
        }
        if (-not $ready) { throw 'PostgreSQL de test non prêt' }
        foreach ($db in @($env2['AIORG_DB_NAME'], $env2['N8N_DB_NAME'])) {
            Invoke-Docker -Arguments @('exec', $pg, 'createdb', '-U', 'postgres', $db) -Quiet | Out-Null
            $r = Invoke-Docker -Arguments @('exec', $pg, 'pg_restore', '-U', 'postgres', '-d', $db, '--no-owner',
                '--no-privileges', '--exit-on-error', "/b/$db.dump") -Quiet -AllowFail
            if ($r.Code -ne 0) { $Problems.Add("pg_restore $db : $($r.Output)") }
        }
        # Comptages : la restauration doit contenir au moins les données du manifeste
        $tables = @('agents', 'missions', 'messages', 'memories', 'approvals', 'audit_log')
        foreach ($t in $tables) {
            $c = (Invoke-Docker -Arguments @('exec', $pg, 'psql', '-U', 'postgres', '-d', $env2['AIORG_DB_NAME'], '-At', '-c',
                "SELECT count(*) FROM $t") -Quiet -AllowFail).Output.Trim()
            $result.counts[$t] = $c
            if ($Mf.PSObject.Properties['stats'] -and $Mf.stats.PSObject.Properties[$t]) {
                if (-not ($c -match '^\d+$') -or [int]$c -lt [int]$Mf.stats.$t) { $Problems.Add("table $t : $c ligne(s) restaurée(s) < $($Mf.stats.$t)") }
            }
        }
        $w = (Invoke-Docker -Arguments @('exec', $pg, 'psql', '-U', 'postgres', '-d', $env2['N8N_DB_NAME'], '-At', '-c',
            'SELECT count(*) FROM workflow_entity') -Quiet -AllowFail).Output.Trim()
        $result.counts['n8n_workflows'] = $w
        if ($Mf.PSObject.Properties['n8n_workflows'] -and (-not ($w -match '^\d+$') -or [int]$w -lt [int]$Mf.n8n_workflows)) {
            $Problems.Add("workflows n8n restaurés : $w < $($Mf.n8n_workflows)")
        }
        # Intégrité de la chaîne d'audit, vérifiée par le code de l'orchestrateur
        $img = (Invoke-Docker -Arguments @('image', 'inspect', 'aiorg/orchestrator:local', '--format', '{{.Id}}') -Quiet -AllowFail)
        if ($img.Code -eq 0) {
            $url = "postgresql+psycopg://postgres:$pw@${pg}:5432/$($env2['AIORG_DB_NAME'])"
            $av = Invoke-Docker -Arguments @('run', '--rm', '--network', $net, '-e', "AIORG_DATABASE_URL=$url",
                '-e', 'AIORG_LLM_MODE=mock', '-v', "$(Join-Path $root 'config'):/app/config:ro",
                '-v', "$(Join-Path $root 'agents'):/app/agents:ro", 'aiorg/orchestrator:local',
                'python', '-m', 'aiorg', 'audit-verify') -Quiet -AllowFail
            $result.audit_verify = $av.Output.Trim()
            if ($av.Code -ne 0) { $Problems.Add("chaîne d'audit restaurée invalide : $($av.Output.Trim())") }
        } else { $result.audit_verify = 'image orchestrateur absente : non vérifié' }
    } catch {
        $Problems.Add("restauration de test : $($_.Exception.Message)")
    } finally {
        Invoke-Docker -Arguments @('rm', '-fv', $pg) -Quiet -AllowFail | Out-Null      # conteneur de test uniquement
        Invoke-Docker -Arguments @('network', 'rm', $net) -Quiet -AllowFail | Out-Null
    }
    return $result
}

# --------------------------------------------------------------------------------------
$targets = @()
if ($Archive) { $targets = @(Get-Item $Archive) }
elseif ($All) { $targets = Get-AllArchives }
else { $targets = @(Get-AllArchives | Select-Object -First 1) }
if ($targets.Count -eq 0) { Write-OpLog $logFile 'aucune archive à vérifier' 'ERROR'; exit 1 }

$failed = 0
foreach ($t in $targets) {
    Write-Step "Vérification $($t.Name)$(if ($RestoreTest) { ' + restauration de test' })"
    $res = Test-Archive $t.FullName ([bool]$RestoreTest)
    if ($res.Ok) {
        $extra = $(if ($res.Restore) { " · restauration : $(($res.Restore.counts | ConvertTo-Json -Compress)) · audit : $($res.Restore.audit_verify)" } else { '' })
        Write-OpLog $logFile "$($res.Archive) : OK$extra"
    } else {
        $failed++
        Write-OpLog $logFile "$($res.Archive) : ÉCHEC — $($res.Problems -join ' | ')" 'ERROR'
    }
    if ($RestoreTest) {
        $rep = [ordered]@{ time = (Get-Date).ToString('o'); archive = $res.Archive; ok = $res.Ok; problems = $res.Problems; restore = $res.Restore }
        Write-Utf8NoBom -Path (Join-Path (Join-Path $cfg.Root 'logs') 'last-restore-test.json') -Text ($rep | ConvertTo-Json -Depth 5)
        $det = $(if ($res.Ok) { "$($res.Archive) · $(($res.Restore.counts | ConvertTo-Json -Compress))" } else { "$($res.Archive) : $($res.Problems -join ' | ')" })
        Send-SupervisionHeartbeat -Component restore_test -Ok ([bool]$res.Ok) -Detail $det | Out-Null
    }
}
if ($failed -gt 0) {
    if (-not $NoAlert) { Send-OwnerAlert "Vérification des sauvegardes : $failed archive(s) en échec (voir $logFile)" -Source 'verification' | Out-Null }
    exit 1
}
Write-Ok "$($targets.Count) archive(s) vérifiée(s)"
exit 0
