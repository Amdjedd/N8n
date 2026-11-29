# Exploitation

Alias conseillé (profil PowerShell) :

```powershell
function aiorg-compose { docker compose --env-file C:\AI-Infrastructure\.env -f C:\AI-Infrastructure\infrastructure\docker\docker-compose.yml @args }
```

## Cycle de vie

| Action | Commande |
|---|---|
| Démarrer | `scripts\start.ps1` (`-Tunnel` pour cloudflared) |
| Arrêter | `scripts\stop.ps1` · `-Down` (supprime les conteneurs, garde les volumes) |
| Urgence | `/killswitch` (Telegram) · `scripts\stop.ps1 -Emergency` |
| Mettre à jour | `scripts\update.ps1` (`-ImportWorkflows` pour forcer le réimport) |
| Diagnostiquer | `scripts\diagnose.ps1 [-SelfTest]` → `reports\diagnose-*.md` |
| Journaux | `aiorg-compose logs -f orchestrator` · `aiorg-compose logs n8n --tail 100` |
| Audit | `aiorg-compose exec orchestrator python -m aiorg audit-verify` · `data/logs/audit.jsonl` dans le volume |
| Coûts | `/budget` · `GET /usage` |

## Sauvegarde et restauration

```powershell
.\scripts\backup.ps1                  # bases aiorg + n8n, données orchestrateur, config\local ; rotation 14
.\scripts\backup.ps1 -IncludeSecrets  # inclut .env : stocker l'archive chiffrée
.\scripts\restore.ps1 -Archive .\backups\aiorg-backup-20261201-080000.zip
```

Planification (exemple, quotidien 02:30) :

```powershell
$a = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument '-NoProfile -ExecutionPolicy Bypass -File C:\AI-Infrastructure\scripts\backup.ps1'
$t = New-ScheduledTaskTrigger -Daily -At 2:30am
Register-ScheduledTask -TaskName 'aiorg-backup' -Action $a -Trigger $t -Description 'Sauvegarde AI Agent Infrastructure'
```

Tester une restauration au moins une fois par trimestre.

## API REST (127.0.0.1:8800, `Authorization: Bearer <AIORG_API_TOKEN>`)

| Méthode | Route | Usage |
|---|---|---|
| GET | `/health` | santé (sans authentification, sans donnée sensible) |
| GET | `/status` | santé détaillée, missions, approbations |
| POST | `/missions` | `{"request", "mode", "agents", "local_only", "wait"}` |
| GET | `/missions`, `/missions/{id}`, `/missions/{id}/messages` | suivi |
| POST | `/missions/{id}/stop` | arrêt |
| GET/POST | `/agents`, `/agents/{id}` (PATCH, DELETE), `/agents/{id}/enable|disable`, PUT `/agents/{id}/permissions` | registre |
| GET | `/approvals?status=pending` | approbations |
| POST | `/approvals/{id}/approve` `{"code"}` · `/approvals/{id}/reject` | décision |
| POST | `/killswitch` `{"active": true}` | arrêt d'urgence |
| POST | `/command` `{"text"}` | même langage que Telegram |
| POST | `/notify` `{"text"}` | notification Telegram (workflows n8n) |
| GET | `/usage`, `/audit/verify` | coûts, intégrité |

Exemple :

```powershell
$h = @{ Authorization = "Bearer $((Get-Content C:\AI-Infrastructure\.env | Select-String '^AIORG_API_TOKEN=').ToString().Split('=',2)[1])" }
Invoke-RestMethod -Method Post http://127.0.0.1:8800/command -Headers $h -ContentType 'application/json' -Body '{"text":"/status"}'
```

## MCP (Claude Code / Claude Desktop sur le HP)

```powershell
claude mcp add aiorg -- docker exec -i aiorg-orchestrator-1 python -m aiorg mcp
```

Outils : `aiorg_status`, `aiorg_list_agents`, `aiorg_start_mission`,
`aiorg_get_mission`, `aiorg_list_approvals`. Aucun outil d'approbation (décision humaine).

## Supervision

- Workflow n8n « Surveillance des services » (Ollama + orchestrateur, toutes les 15 min).
- Healthchecks Docker sur les trois services ; politique `restart: unless-stopped`.
- Rotation des journaux Docker : 5 × 10 Mo par service.
