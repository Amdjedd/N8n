<#
.SYNOPSIS
  Enregistre les tâches planifiées Windows d'AI Agent Infrastructure
  (dossier du Planificateur : \AIORG\).

.DESCRIPTION
  \AIORG\Autostart       à l'ouverture de session (+1 min) : démarre Ollama,
                         Docker Desktop et la pile (start.ps1 -Log).
  \AIORG\Backup          chaque jour (défaut 02:30) : backup.ps1 (GFS 7/4/6).
  \AIORG\RestoreTest     chaque dimanche 04:00 : verify-backup.ps1 -RestoreTest.
  Paramètres : exécution dès que possible si l'horaire a été manqué (PC
  éteint), pas d'instances multiples, durée max 2 h.
  Limite connue : Docker Desktop ne fonctionne que dans une session
  utilisateur ouverte ; les tâches s'exécutent donc dans votre session.
#>
[CmdletBinding()]
param(
    [string]$BackupTime = '02:30',
    [string]$RestoreTestTime = '04:00',
    [switch]$Unregister
)
$ErrorActionPreference = 'Stop'
Import-Module (Join-Path (Split-Path -Parent $MyInvocation.MyCommand.Path) 'lib/Common.psm1') -Force -DisableNameChecking
if (-not (Test-IsWindows)) { Write-Fail 'Windows uniquement'; exit 1 }
$root = Get-AiorgRoot
$taskPath = '\AIORG\'

if ($Unregister) {
    Get-ScheduledTask -TaskPath $taskPath -ErrorAction SilentlyContinue | Unregister-ScheduledTask -Confirm:$false
    Write-Ok 'Tâches \AIORG\ supprimées'
    exit 0
}

$ps = (Get-Command powershell.exe).Source
$user = "$env:USERDOMAIN\$env:USERNAME"
function New-AiorgAction([string]$Script, [string]$Arguments = '') {
    $file = Join-Path $root "scripts\$Script"
    return New-ScheduledTaskAction -Execute $ps -WorkingDirectory $root `
        -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$file`" $Arguments"
}
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Hours 2) -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited

$logon = New-ScheduledTaskTrigger -AtLogOn -User $user
$logon.Delay = 'PT1M'
$tasks = @(
    @{ Name = 'Autostart';   Action = (New-AiorgAction 'start.ps1' '-Log'); Trigger = $logon;
       Desc = 'Démarre Ollama, Docker Desktop et la pile AI Agent Infrastructure' },
    @{ Name = 'Backup';      Action = (New-AiorgAction 'backup.ps1');
       Trigger = (New-ScheduledTaskTrigger -Daily -At $BackupTime);
       Desc = 'Sauvegarde quotidienne (rotation 7 quotidiennes / 4 hebdomadaires / 6 mensuelles)' },
    @{ Name = 'RestoreTest'; Action = (New-AiorgAction 'verify-backup.ps1' '-RestoreTest');
       Trigger = (New-ScheduledTaskTrigger -Weekly -DaysOfWeek Sunday -At $RestoreTestTime);
       Desc = 'Test hebdomadaire de restauration dans un environnement isolé' }
)
foreach ($t in $tasks) {
    Register-ScheduledTask -TaskName $t.Name -TaskPath $taskPath -Action $t.Action -Trigger $t.Trigger `
        -Settings $settings -Principal $principal -Description $t.Desc -Force | Out-Null
    $info = Get-ScheduledTask -TaskPath $taskPath -TaskName $t.Name
    Write-Ok "$taskPath$($t.Name) : $($info.State)"
}

# Démarrage automatique de Docker Desktop (information ; la tâche Autostart le lance de toute façon)
foreach ($f in @((Join-Path $env:APPDATA 'Docker\settings-store.json'), (Join-Path $env:APPDATA 'Docker\settings.json'))) {
    if (Test-Path $f) {
        $j = Get-Content $f -Raw | ConvertFrom-Json
        $v = $(if ($j.PSObject.Properties['AutoStart']) { $j.AutoStart } elseif ($j.PSObject.Properties['autoStart']) { $j.autoStart } else { 'inconnu' })
        Write-Info2 "Docker Desktop « Start when you sign in » : $v (réglage dans Docker Desktop > Settings > General)"
        break
    }
}
# Source du journal d'événements utilisée par les alertes d'échec (Send-OwnerAlert, ID 901).
# Sa création exige une fois les droits administrateur ; ensuite l'écriture est permise à l'utilisateur.
if (Test-AiorgEventSource) { Write-Ok 'Journal d''événements : source AIORG enregistrée' }
else {
    $isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
        [Security.Principal.WindowsBuiltInRole]::Administrator)
    if ($isAdmin) {
        & eventcreate.exe /T INFORMATION /ID 900 /L APPLICATION /SO AIORG /D 'Enregistrement de la source AIORG' 2>&1 | Out-Null
        if (Test-AiorgEventSource) { Write-Ok 'Journal d''événements : source AIORG créée' } else { Write-Warn2 'Journal d''événements : création de la source AIORG en échec' }
    } else {
        Write-Warn2 "Journal d'événements : source AIORG absente, les alertes d'échec n'y seront pas écrites. À faire $(Get-EventSourceHint)"
    }
}
Write-Info2 'Vérification : Get-ScheduledTask -TaskPath \AIORG\ | Get-ScheduledTaskInfo'
