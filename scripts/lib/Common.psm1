# =====================================================================
# Fonctions communes aux scripts AI Agent Infrastructure
# Compatible Windows PowerShell 5.1 et PowerShell 7+.
# Fichier encodé UTF-8 avec BOM (requis par PowerShell 5.1 pour les accents).
# =====================================================================
Set-StrictMode -Version 2.0

$script:Report = New-Object System.Collections.Generic.List[object]

# ---------------------------------------------------------------- affichage
function Write-Step([string]$Message) { Write-Host "`n==> $Message" -ForegroundColor Cyan }
function Write-Ok([string]$Message)   { Write-Host "  [OK]   $Message" -ForegroundColor Green }
function Write-Warn2([string]$Message){ Write-Host "  [WARN] $Message" -ForegroundColor Yellow }
function Write-Fail([string]$Message) { Write-Host "  [FAIL] $Message" -ForegroundColor Red }
function Write-Info2([string]$Message){ Write-Host "  [INFO] $Message" -ForegroundColor Gray }

function Add-Check {
    param([string]$Name, [ValidateSet('OK','WARN','FAIL','INFO')][string]$Status, [string]$Detail = '')
    $script:Report.Add([pscustomobject]@{ Name = $Name; Status = $Status; Detail = $Detail })
    switch ($Status) {
        'OK'   { Write-Ok   "$Name $(if ($Detail) { "- $Detail" })" }
        'WARN' { Write-Warn2 "$Name $(if ($Detail) { "- $Detail" })" }
        'FAIL' { Write-Fail "$Name $(if ($Detail) { "- $Detail" })" }
        'INFO' { Write-Info2 "$Name $(if ($Detail) { "- $Detail" })" }
    }
}

function Get-CheckReport { return $script:Report }
function Reset-CheckReport { $script:Report.Clear() }

# ---------------------------------------------------------------- chemins
function Get-AiorgRoot {
    return (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
}

function Get-ComposeFile { Join-Path (Get-AiorgRoot) 'infrastructure\docker\docker-compose.yml' }
function Get-EnvPath { Join-Path (Get-AiorgRoot) '.env' }

# ---------------------------------------------------------------- commandes natives
function Test-Command([string]$Name) {
    return [bool](Get-Command $Name -ErrorAction SilentlyContinue)
}

function Invoke-Native {
    <#
      Exécute une commande native sans que stderr (progression docker, git)
      ne soit transformé en erreur bloquante sous PowerShell 5.1.
    #>
    param([Parameter(Mandatory)][string]$File, [string[]]$Arguments = @(),
          [switch]$Quiet, [switch]$AllowFail)
    $prev = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $out = & $File @Arguments 2>&1 | ForEach-Object { "$_" }
        $code = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $prev
    }
    if (-not $Quiet -and $out) { $out | ForEach-Object { Write-Host "      $_" -ForegroundColor DarkGray } }
    if ($code -ne 0 -and -not $AllowFail) {
        throw "Commande en échec (code $code) : $File $($Arguments -join ' ')"
    }
    return [pscustomobject]@{ Code = $code; Output = (@($out) -join "`n") }
}

function Invoke-Compose {
    param([string[]]$Arguments, [switch]$Quiet, [switch]$AllowFail)
    $base = @('compose', '--env-file', (Get-EnvPath), '-f', (Get-ComposeFile))
    return Invoke-Native -File 'docker' -Arguments ($base + $Arguments) -Quiet:$Quiet -AllowFail:$AllowFail
}

# ---------------------------------------------------------------- secrets / .env
function New-Secret([int]$Bytes = 24) {
    $buffer = New-Object byte[] $Bytes
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($buffer) } finally { $rng.Dispose() }
    return (($buffer | ForEach-Object { $_.ToString('x2') }) -join '')
}

function ConvertFrom-SecureToPlain([System.Security.SecureString]$Secure) {
    if (-not $Secure -or $Secure.Length -eq 0) { return '' }
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($Secure)
    try { return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr) }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }
}

function Read-EnvFile([string]$Path) {
    $map = [ordered]@{}
    if (-not (Test-Path $Path)) { return $map }
    foreach ($line in [System.IO.File]::ReadAllLines($Path)) {
        if ($line -match '^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=(.*)$') { $map[$Matches[1]] = $Matches[2].Trim() }
    }
    return $map
}

function Write-Utf8NoBom([string]$Path, [string]$Text) {
    $enc = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($Path, $Text, $enc)
}

function Merge-EnvFile {
    <#
      Construit .env à partir de .env.example :
       - conserve TOUTES les valeurs déjà présentes dans .env (jamais écrasées) ;
       - ajoute les nouvelles variables du modèle (mises à jour du projet) ;
       - remplace chaque CHANGE_ME restant par un secret aléatoire ;
       - applique les valeurs fournies dans -Overrides uniquement si la
         variable est vide ou à générer.
      Retourne la liste des variables ajoutées.
    #>
    param([string]$ExamplePath, [string]$EnvPath, [hashtable]$Overrides = @{})
    $existing = Read-EnvFile $EnvPath
    $added = New-Object System.Collections.Generic.List[string]
    $lines = New-Object System.Collections.Generic.List[string]
    $seen = @{}
    foreach ($line in [System.IO.File]::ReadAllLines($ExamplePath)) {
        if ($line -match '^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=(.*)$') {
            $key = $Matches[1]; $default = $Matches[2].Trim(); $seen[$key] = $true
            if ($existing.Contains($key)) {
                $value = $existing[$key]
            } else {
                $value = $default; $added.Add($key)
            }
            if (($value -eq '' -or $value -like 'CHANGE_ME*') -and $Overrides.ContainsKey($key) -and $Overrides[$key]) {
                $value = $Overrides[$key]
            }
            if ($value -like 'CHANGE_ME*') { $value = New-Secret 24 }
            $lines.Add("$key=$value")
        } else {
            $lines.Add($line)
        }
    }
    $extra = @($existing.Keys | Where-Object { -not $seen.ContainsKey($_) })
    if ($extra.Count -gt 0) {
        $lines.Add(''); $lines.Add('# --- Variables personnelles conservées (absentes du modèle) ---')
        foreach ($k in $extra) { $lines.Add("$k=$($existing[$k])") }
    }
    Write-Utf8NoBom -Path $EnvPath -Text (($lines -join "`n") + "`n")
    return $added
}

function Protect-File([string]$Path) {
    # Lecture/écriture réservées à l'utilisateur courant, SYSTEM et Administrateurs (SID : indépendant de la langue)
    if ($env:OS -ne 'Windows_NT') { return }
    $user = "$env:USERDOMAIN\$env:USERNAME"
    Invoke-Native -File 'icacls' -Arguments @($Path, '/inheritance:r', '/grant:r', "${user}:(M)",
        '*S-1-5-18:(F)', '*S-1-5-32-544:(F)') -Quiet | Out-Null
}

# ---------------------------------------------------------------- réseau / services
function Test-PortListening([int]$Port) {
    try {
        $c = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction Stop | Select-Object -First 1
        if ($c) {
            $p = Get-Process -Id $c.OwningProcess -ErrorAction SilentlyContinue
            return [pscustomobject]@{ InUse = $true; Process = $(if ($p) { $p.ProcessName } else { "PID $($c.OwningProcess)" }) }
        }
    } catch { }
    return [pscustomobject]@{ InUse = $false; Process = '' }
}

function Wait-HttpOk {
    param([string]$Url, [int]$TimeoutSec = 180, [hashtable]$Headers = @{})
    $deadline = (Get-Date).AddSeconds($TimeoutSec)
    while ((Get-Date) -lt $deadline) {
        try {
            $r = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 5 -Headers $Headers
            if ($r.StatusCode -eq 200) { return $true }
        } catch { }
        Start-Sleep -Seconds 3
    }
    return $false
}

function Get-OllamaModels([string]$BaseUrl = 'http://127.0.0.1:11434') {
    try {
        $r = Invoke-RestMethod -Uri "$BaseUrl/api/tags" -TimeoutSec 5
        return @($r.models | ForEach-Object { $_.name })
    } catch { return $null }
}

function Get-ConfiguredOllamaModels {
    $path = Join-Path (Get-AiorgRoot) 'config\models.yaml'
    $models = @()
    foreach ($line in [System.IO.File]::ReadAllLines($path)) {
        if ($line -match '^\s*-\s*ollama/(\S+)') { $models += $Matches[1] }
    }
    return @($models | Select-Object -Unique)
}

function Test-DockerReady {
    if (-not (Test-Command 'docker')) { return $false }
    $r = Invoke-Native -File 'docker' -Arguments @('info', '--format', '{{.ServerVersion}}') -Quiet -AllowFail
    return ($r.Code -eq 0)
}

function Start-DockerDesktop([int]$TimeoutSec = 180) {
    if (Test-DockerReady) { return $true }
    $exe = Join-Path $env:ProgramFiles 'Docker\Docker\Docker Desktop.exe'
    if (Test-Path $exe) {
        Write-Info2 'Démarrage de Docker Desktop...'
        Start-Process -FilePath $exe | Out-Null
        $deadline = (Get-Date).AddSeconds($TimeoutSec)
        while ((Get-Date) -lt $deadline) {
            Start-Sleep -Seconds 5
            if (Test-DockerReady) { return $true }
        }
    }
    return $false
}

function Start-OllamaIfNeeded {
    if ($null -ne (Get-OllamaModels)) { return $true }
    $app = Join-Path $env:LOCALAPPDATA 'Programs\Ollama\ollama app.exe'
    if (Test-Path $app) { Start-Process -FilePath $app | Out-Null }
    elseif (Test-Command 'ollama') { Start-Process -FilePath 'ollama' -ArgumentList 'serve' -WindowStyle Hidden | Out-Null }
    for ($i = 0; $i -lt 20; $i++) {
        Start-Sleep -Seconds 2
        if ($null -ne (Get-OllamaModels)) { return $true }
    }
    return $false
}

function Get-ApiHeaders {
    $envMap = Read-EnvFile (Get-EnvPath)
    return @{ Authorization = "Bearer $($envMap['AIORG_API_TOKEN'])" }
}

# ---------------------------------------------------------------- rapport
function Save-CheckReport {
    param([string]$Title, [string]$FileName, [string[]]$Extra = @())
    $dir = Join-Path (Get-AiorgRoot) 'reports'
    if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Path $dir | Out-Null }
    $path = Join-Path $dir $FileName
    $sb = New-Object System.Text.StringBuilder
    [void]$sb.AppendLine("# $Title")
    [void]$sb.AppendLine('')
    [void]$sb.AppendLine("Date : $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') · Machine : $env:COMPUTERNAME")
    [void]$sb.AppendLine('')
    [void]$sb.AppendLine('| Contrôle | Statut | Détail |')
    [void]$sb.AppendLine('|---|---|---|')
    foreach ($c in $script:Report) {
        $detail = ($c.Detail -replace '\|', '/' -replace "`r?`n", ' ')
        [void]$sb.AppendLine("| $($c.Name) | $($c.Status) | $detail |")
    }
    $fails = @($script:Report | Where-Object { $_.Status -eq 'FAIL' }).Count
    $warns = @($script:Report | Where-Object { $_.Status -eq 'WARN' }).Count
    [void]$sb.AppendLine('')
    [void]$sb.AppendLine("**Bilan : $fails échec(s), $warns avertissement(s).**")
    foreach ($e in $Extra) { [void]$sb.AppendLine(''); [void]$sb.AppendLine($e) }
    Write-Utf8NoBom -Path $path -Text $sb.ToString()
    return $path
}

Export-ModuleMember -Function *
