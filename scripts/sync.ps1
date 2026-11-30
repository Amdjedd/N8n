<#
.SYNOPSIS
  Synchronisation GitHub du projet, sans jamais publier de donnée locale.

.DESCRIPTION
  status    état local/distant (avance/retard, fichiers modifiés)
  pull      récupère GitHub (délègue à update.ps1 : sauvegarde, ff-only,
            fusion des nouvelles variables .env, redémarrage)
  push      publie les modifications locales : contrôle anti-secrets,
            refus de .env / config/local / data, commit avec votre identité,
            intégration des changements distants par fusion (jamais de
            réécriture ni de --force), puis push
  identity  configure l'identité Git du dépôt (Amdjedd, adresse noreply)

.EXAMPLE
  .\scripts\sync.ps1 status
  .\scripts\sync.ps1 push -Message "config: ajout d'un workflow"
#>
[CmdletBinding()]
param(
    [ValidateSet('status', 'pull', 'push', 'identity')][string]$Action = 'status',
    [string]$Message = '',
    [string]$Name = 'Amdjedd',
    [string]$Email = '161546802+Amdjedd@users.noreply.github.com',
    [switch]$NoRestart
)
$ErrorActionPreference = 'Stop'
Import-Module (Join-Path (Split-Path -Parent $MyInvocation.MyCommand.Path) 'lib/Common.psm1') -Force -DisableNameChecking
$root = Get-AiorgRoot
Set-Location $root
function G([string[]]$a, [switch]$AllowFail) { return Invoke-Native -File 'git' -Arguments $a -Quiet -AllowFail:$AllowFail }

$SecretPatterns = @(
    'sk-ant-(api|admin)\d{2}-[A-Za-z0-9_\-]{20,}',
    '\b\d{8,10}:AA[A-Za-z0-9_\-]{33,}',
    '\bgh[pousr]_[A-Za-z0-9]{36}\b',
    '\bAKIA[0-9A-Z]{16}\b',
    '-----BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY-----'
)
$Forbidden = '^(\.env$|\.env\.|config/local/|data/|backups/|reports/)'

switch ($Action) {
    'identity' {
        G @('config', 'user.name', $Name) | Out-Null
        G @('config', 'user.email', $Email) | Out-Null
        Write-Ok "Identité du dépôt : $Name <$Email>"
        Write-Info2 "Pour tous vos dépôts : git config --global user.name `"$Name`" ; git config --global user.email `"$Email`""
    }
    'status' {
        G @('fetch', '--quiet', 'origin') -AllowFail | Out-Null
        $branch = (G @('rev-parse', '--abbrev-ref', 'HEAD')).Output.Trim()
        $counts = (G @('rev-list', '--left-right', '--count', "HEAD...origin/$branch") -AllowFail).Output.Trim() -split '\s+'
        Write-Step "Dépôt $root — branche $branch"
        if ($counts.Count -eq 2) { Write-Info2 "en avance : $($counts[0]) commit(s) · en retard : $($counts[1]) commit(s)" }
        Write-Info2 "identité : $((G @('config', 'user.name') -AllowFail).Output.Trim()) <$((G @('config', 'user.email') -AllowFail).Output.Trim())>"
        $st = (G @('status', '--short')).Output
        if ($st.Trim()) { Write-Info2 "modifications locales :`n$st" } else { Write-Ok 'aucune modification locale' }
    }
    'pull' {
        exit (Invoke-AiorgScript -Name 'update.ps1' -Arguments $(if ($NoRestart) { @('-NoRestart') } else { @() }))
    }
    'push' {
        if (-not $Message) { Write-Fail 'Message de commit requis : -Message "..."'; exit 1 }
        if (-not (G @('config', 'user.email') -AllowFail).Output.Trim()) { & $PSCommandPath identity }
        G @('add', '-A') | Out-Null
        $staged = @((G @('diff', '--cached', '--name-only')).Output -split "`n" | Where-Object { $_ })
        if ($staged.Count -eq 0) { Write-Ok 'Rien à publier'; exit 0 }
        $bad = @($staged | Where-Object { $_ -match $Forbidden })
        $leaks = @()
        foreach ($f in $staged) {
            $p = Join-Path $root $f
            if (-not (Test-Path $p -PathType Leaf)) { continue }
            $text = [IO.File]::ReadAllText($p)
            foreach ($pat in $SecretPatterns) { if ($text -match $pat) { $leaks += $f; break } }
        }
        if ($bad.Count -or $leaks.Count) {
            G @('reset', '--quiet') | Out-Null
            if ($bad.Count) { Write-Fail "Fichiers locaux interdits à la publication : $($bad -join ', ')" }
            if ($leaks.Count) { Write-Fail "Secret probable détecté dans : $($leaks -join ', ')" }
            exit 1
        }
        G @('commit', '--quiet', '-m', $Message) | Out-Null
        $branch = (G @('rev-parse', '--abbrev-ref', 'HEAD')).Output.Trim()
        G @('fetch', '--quiet', 'origin', $branch) | Out-Null
        $behind = [int]((G @('rev-list', '--count', "HEAD..origin/$branch")).Output.Trim())
        if ($behind -gt 0) {
            $m = G @('merge', '--no-edit', "origin/$branch") -AllowFail
            if ($m.Code -ne 0) {
                Write-Fail "Conflit avec GitHub : résolvez les fichiers listés par 'git status', puis 'git commit' et relancez. Rien n'a été perdu ni publié."
                exit 1
            }
            Write-Ok "Changements distants intégrés ($behind commit(s))"
        }
        $p = G @('push', 'origin', "HEAD:$branch") -AllowFail
        if ($p.Code -ne 0) { Write-Fail "Push refusé : $($p.Output)"; exit 1 }
        Write-Ok "Publié sur origin/$branch"
    }
}
