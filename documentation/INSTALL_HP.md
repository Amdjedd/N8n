# Installation et récupération sur le HP (Windows 11)

## 0. Prérequis

| Composant | Version testée / attendue | Remarque |
|---|---|---|
| Windows 11 | build ≥ 22000 | PowerShell 5.1 inclus (PowerShell 7 accepté) |
| WSL2 | `wsl --status` OK | requis par Docker Desktop |
| Docker Desktop | moteur ≥ 27, Compose v2 | « Use WSL 2 based engine » activé |
| Git | 2.4x | `winget install Git.Git` |
| Ollama | déjà installé | API sur `127.0.0.1:11434` |
| Espace disque | ≥ 40 Go libres | images ~3 Go + modèles |

`install.ps1` propose d'installer via `winget` ce qui manque (avec confirmation).

## 1. Méthode A — via Claude Code (recommandée)

Dans Claude Code sur le HP :

> MON HP EST CONNECTÉ. RÉCUPÈRE LE PROJET GITHUB ET INSTALLE MON INFRASTRUCTURE.

Claude Code suit `CLAUDE.md` : vérifications, clonage dans `C:\AI-Infrastructure`,
`install.ps1 -NonInteractive`, puis vous demande de renseigner **vous-même** les
secrets dans `.env` (il ne doit jamais les recevoir dans la conversation).

## 2. Méthode B — manuelle

```powershell
git clone --branch claude/ai-agent-infrastructure-f4k8j8 https://github.com/Amdjedd/N8n.git C:\AI-Infrastructure
cd C:\AI-Infrastructure
powershell -ExecutionPolicy Bypass -File .\scripts\install.ps1
```

Saisies masquées proposées : jeton Telegram, identifiant Telegram, clé Anthropic
(toutes facultatives, modifiables ensuite dans `.env`).

Options utiles :

| Option | Effet |
|---|---|
| `-NonInteractive` | aucune question ; secrets internes générés, jetons externes vides |
| `-AutoInstall` | avec `-NonInteractive` : installe les prérequis manquants via winget |
| `-PullModels "qwen3:8b,nomic-embed-text"` | télécharge **uniquement** ces modèles |
| `-SkipWorkflows` | n'importe pas les workflows n8n |
| `-SkipRestartTest` | saute le test de redémarrage |
| `-RepoUrl`, `-Branch` | autre dépôt/branche |

## 3. Ce que fait install.ps1

1. Système : Windows, PowerShell, RAM, CPU, GPU, disque, WSL2.
2. Prérequis : Git, Docker Desktop (démarrage auto), Ollama, ports 8800/5678.
3. Projet : clone ou mise à jour, contrôle des fichiers attendus.
4. `.env` : création depuis `.env.example`, secrets aléatoires, ACL restreinte ;
   un `.env` existant n'est **jamais écrasé** (seules les nouvelles variables sont ajoutées).
5. Modèles : inventaire vs profils de `config/models.yaml` (aucun téléchargement implicite).
6. Docker : `build`, `up -d`, attente de santé, test Ollama **depuis** un conteneur.
7. n8n : import + publication des 4 workflows, redémarrage de n8n.
8. Telegram : vérification du jeton (`getMe`) et de la liste blanche.
9. Autotest `python -m aiorg selftest --live` : communication inter-agents, débat,
   approbation (agent refusé, propriétaire accepté), mémoire, création d'agent,
   arrêt d'urgence, intégrité de l'audit, connectivité PostgreSQL/Ollama,
   une génération Ollama réelle avec le plus petit modèle installé.
10. Redémarrage complet de la pile et re-vérification.
11. Rapport : `reports\install-report-<date>.md` (non versionné).

## 4. Après l'installation

1. http://localhost:5678 : créer le compte propriétaire n8n.
2. Telegram : envoyer `/start`, puis `/health` au bot.
3. Modèles : `ollama pull qwen3:8b` et `ollama pull nomic-embed-text` (si validés).
4. Périmètre lab : `config\local\policy.yaml` (voir §6).
5. Docker Desktop : Paramètres > General > « Start Docker Desktop when you sign in ».

## 5. Mise à jour future

```powershell
cd C:\AI-Infrastructure
.\scripts\update.ps1
```

Préservés : `.env`, `config\local\`, `data\`, `backups\`, `reports\`, volumes Docker.
Une sauvegarde est faite avant la mise à jour ; la mise à jour est refusée si des
fichiers **suivis** ont été modifiés (mettez vos réglages dans `config\local\`).

## 6. Personnalisation sans conflit Git

Les fichiers `config\local\<nom>.yaml` sont fusionnés au-dessus de `config\<nom>.yaml` :

```yaml
# config\local\policy.yaml
lab_scope:
  networks: [192.168.56.0/24, 10.20.0.0/24]
  hostnames: ["*.lab.local", kali.lab.local]
```

```yaml
# config\local\models.yaml — exemple : Sonnet pour le Manager (choix du propriétaire)
profiles:
  manager:
    chain: [claude/claude-sonnet-5-5, ollama/qwen3:14b, ollama/qwen3:8b]
```

Puis `docker compose ... restart orchestrator` (ou `scripts\stop.ps1; scripts\start.ps1`).

## 7. Dépannage

| Symptôme | Diagnostic | Correction |
|---|---|---|
| `Ollama depuis Docker : FAIL` | `docker compose ... exec orchestrator python -c "import urllib.request;print(urllib.request.urlopen('http://host.docker.internal:11434/api/tags').read()[:80])"` | Avec Docker Desktop, `host.docker.internal` atteint en général les services de l'hôte. Sinon : `[Environment]::SetEnvironmentVariable('OLLAMA_HOST','0.0.0.0:11434','User')`, redémarrer Ollama, **et** n'autoriser que le sous-réseau WSL : `New-NetFirewallRule -DisplayName 'Ollama WSL uniquement' -Direction Inbound -Protocol TCP -LocalPort 11434 -RemoteAddress 172.16.0.0/12 -Action Allow` ; vérifier qu'aucune règle existante n'autorise `ollama.exe` depuis tout le réseau (`Get-NetFirewallApplicationFilter -Program *ollama*`). |
| Port 8800/5678 occupé | `Get-NetTCPConnection -LocalPort 8800 -State Listen` | libérer le port ou changer `N8N_PORT` / le mapping 8800 |
| `aiorg doctor` : aucun profil utilisable | `ollama list` | télécharger un modèle des profils (`documentation/MODELS.md`) |
| Missions `failed` « aucun modèle » | `/health` | Ollama arrêté ou sans modèle, et Claude non configuré |
| Accents illisibles dans la console | PowerShell 5.1 | `chcp 65001` ou utiliser PowerShell 7 (les scripts sont en UTF-8 avec BOM) |
| `update.ps1` refuse | fichiers suivis modifiés | `git status` ; déplacer les réglages vers `config\local\` |
| Bot muet | journaux : `docker compose ... logs orchestrator` | vérifier `TELEGRAM_ALLOWED_USER_IDS` (votre ID numérique) et `TELEGRAM_MODE=polling` |

Commande de base Compose (depuis `C:\AI-Infrastructure`) :
`docker compose --env-file .env -f infrastructure\docker\docker-compose.yml <commande>`
