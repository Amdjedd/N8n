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
| État de tous les composants | `scripts\status.ps1` |
| Diagnostiquer | `scripts\diagnose.ps1 [-SelfTest]` → `reports\diagnose-*.md` |
| Journaux | `aiorg-compose logs -f orchestrator` · `aiorg-compose logs n8n --tail 100` |
| Audit | `aiorg-compose exec orchestrator python -m aiorg audit-verify` · `data/logs/audit.jsonl` dans le volume |
| Coûts | `/budget` · `GET /usage` |

## Sauvegardes (GFS 7 / 4 / 6)

| Élément sauvegardé | Méthode |
|---|---|
| Bases `aiorg` (agents, mémoires, missions, messages, approbations, audit, usage) et `n8n` | `pg_dump -Fc` dans le conteneur (instantané cohérent ; jamais de copie de fichiers à chaud) |
| Rôles PostgreSQL | `pg_dumpall --globals-only` |
| Workflows et identifiants n8n | `n8n export:workflow/credentials` (identifiants restant chiffrés) |
| Agents (y compris dynamiques) | export YAML lisible |
| Journal d'audit JSONL, `config\local\` | copie |
| `.env` | chiffré DPAPI pour votre compte Windows (`AIORG_BACKUP_ENV_MODE=dpapi`) |

Emplacement : `AIORG_BACKUP_ROOT` (défaut `C:\AI-Backups`, hors dépôt) → `daily\`, `weekly\`,
`monthly\`, `manual\`, `logs\`. Copie externe : `AIORG_BACKUP_SECONDARY` (ex. `E:\AI-Backups`,
`\\nas\aiorg`). Rétention : `AIORG_BACKUP_KEEP_DAILY/WEEKLY/MONTHLY` (7/4/6), manuelles : 10.
Chaque archive : `MANIFEST.json` (comptages, SHA-256 de chaque fichier) + `.sha256`.

```powershell
.\scripts\backup.ps1                              # quotidienne + promotions hebdo/mensuelle + rotation + copie externe
.\scripts\backup.ps1 -Mode manual -Tag avant-test  # sauvegarde manuelle étiquetée
.\scripts\verify-backup.ps1                       # intégrité de la dernière archive
.\scripts\verify-backup.ps1 -All                  # toutes les archives
.\scripts\verify-backup.ps1 -RestoreTest          # restauration complète dans un environnement isolé
.\scripts\restore.ps1                             # = restauration de TEST (par défaut, sans risque)
.\scripts\restore.ps1 -Archive <zip> -Target production   # restauration réelle (confirmation RESTAURER)
```

Restauration de test : réseau et conteneur PostgreSQL dédiés `aiorg-restoretest-*`, restauration,
comparaison des comptages au manifeste, vérification de la chaîne d'audit par l'image de
l'orchestrateur, puis suppression de cet environnement. La production n'est jamais touchée.

Restauration en production : vérification de l'archive → sauvegarde `pre-restore` → arrêt
orchestrateur/n8n → `pg_restore --clean --single-transaction` (échec = base inchangée) → redémarrage.

Échec d'une sauvegarde ou d'une vérification : `logs\LAST_FAILURE.txt`, alerte Telegram (via
l'orchestrateur, sinon directement), événement Windows (journal Application, source AIORG, ID 901).

## Tâches planifiées (`scripts\register-tasks.ps1`)

| Tâche | Déclencheur | Action |
|---|---|---|
| `\AIORG\Autostart` | ouverture de session + 1 min | `start.ps1 -Log` (Ollama, Docker Desktop, pile) |
| `\AIORG\Backup` | chaque jour 02:30 (rattrapage si PC éteint) | `backup.ps1` |
| `\AIORG\RestoreTest` | dimanche 04:00 | `verify-backup.ps1 -RestoreTest` |

Docker Desktop ne fonctionne qu'une fois la session Windows ouverte : les services démarrent après
la connexion. `scripts\register-tasks.ps1 -Unregister` supprime les tâches.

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

## Synchronisation GitHub (`scripts\sync.ps1`)

| Commande | Effet |
|---|---|
| `.\scripts\sync.ps1 status` | avance/retard sur GitHub, identité, modifications locales |
| `.\scripts\sync.ps1 pull` | récupère GitHub (= `update.ps1` : sauvegarde, ff-only, nouvelles variables `.env`) |
| `.\scripts\sync.ps1 push -Message "..."` | publie : contrôle anti-secrets, refus de `.env`/`config\local`/`data`, fusion des changements distants, push (jamais de `--force`) |
| `.\scripts\sync.ps1 identity` | identité du dépôt : `Amdjedd <161546802+Amdjedd@users.noreply.github.com>` |

Données personnelles et configuration locale restent hors Git (`.gitignore`) : `.env`,
`config\local\`, `data\`, `reports\`, sauvegardes (`C:\AI-Backups`).
