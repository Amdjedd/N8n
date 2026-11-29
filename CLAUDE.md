# Instructions pour Claude Code — AI Agent Infrastructure

Ce dépôt contient l'organisation multi-agents IA personnelle du propriétaire
(ingénieur cybersécurité). Machine d'exécution finale : **PC HP Windows 11,
64 Go RAM, Intel, Ollama natif, Docker Desktop**. Chemin cible :
`C:\AI-Infrastructure`. Langue de travail : **français**, style technique.

Avant toute action, lire : `INSTALLATION_STATUS.md`, `NEXT_STEPS.md`,
`DECISIONS.md`, `SECURITY.md`.

## Procédure « MON HP EST CONNECTÉ… » (installation sur le HP)

Exécuter **sur le HP** (PowerShell), dans cet ordre, en rendant compte à chaque étape :

1. **Diagnostic réel** (ne rien supposer) : `$PSVersionTable`, `Get-CimInstance Win32_OperatingSystem`,
   `Win32_Processor`, `Win32_ComputerSystem` (RAM), `Win32_VideoController` (Intel Arc), `Get-PSDrive C`,
   `wsl --status`, `systeminfo` (virtualisation), `docker version`, `git --version`, `gh --version`,
   `ollama --version`, `ollama list`, ports (`Get-NetTCPConnection -State Listen`).
2. **Sauvegarder avant toute modification** : si `C:\AI-Infrastructure` existe et contient du travail,
   copie horodatée (`Copy-Item -Recurse C:\AI-Infrastructure C:\AI-Backups\pre-sync-<date>`) et
   `git stash list` / `git status` ; ne jamais supprimer de travail local.
3. **Synchroniser GitHub** :
   - absent : `git clone --branch claude/ai-agent-infrastructure-f4k8j8 https://github.com/Amdjedd/N8n.git C:\AI-Infrastructure`
   - présent : `git fetch origin` ; comparer (`git log --oneline HEAD..origin/<branche>` et inverse) ;
     l'historique distant a été **réécrit** le 2026-11-29 (réattribution à Amdjedd, ADR-015) : un clone
     antérieur doit être réaligné sans perte (`git branch sauvegarde-locale` puis
     `git reset --keep origin/<branche>` et réappliquer les commits locaux par `git cherry-pick`).
   - identité : `scripts\sync.ps1 identity` (Amdjedd <161546802+Amdjedd@users.noreply.github.com>).
4. **Lire** : `README.md`, `ARCHITECTURE.md`, `documentation\INSTALL_HP.md`, `documentation\MODELS.md`.
5. **Installer** : `powershell -ExecutionPolicy Bypass -File C:\AI-Infrastructure\scripts\install.ps1 -NonInteractive`
   (secrets internes générés ; sauvegarde initiale ; test de restauration isolé ; tâches planifiées).
6. **Secrets du propriétaire** : lui demander d'éditer lui-même `notepad C:\AI-Infrastructure\.env`
   (`TELEGRAM_BOT_TOKEN`, `TELEGRAM_ALLOWED_USER_IDS`, optionnellement `ANTHROPIC_API_KEY`,
   `AIORG_BACKUP_SECONDARY`). **Ne jamais demander, afficher, journaliser ou committer un secret.**
   Puis `scripts\stop.ps1; scripts\start.ps1`.
7. **Modèles** : étudier sur la machine (noms exacts, tailles, RAM libre, Intel Arc/Vulkan selon
   `documentation\MODELS.md` §6) ; proposer la liste ; `ollama pull` **uniquement après accord**.
   Mesurer chaque modèle (temps, RAM, `ollama ps` PROCESSOR) ; ne jamais affirmer un usage GPU non prouvé.
8. **Valider** : `scripts\status.ps1`, `scripts\diagnose.ps1 -SelfTest`, `scripts\verify-backup.ps1 -RestoreTest`,
   persistance (redémarrage Docker, recréation des conteneurs), Telegram si configuré.
   **Interdit : `docker compose down -v`, `docker volume rm`, `docker system prune --volumes`.**
9. **Rapport** : synthétiser `reports\install-report-*.md`, mettre à jour « Installation HP » dans
   `INSTALLATION_STATUS.md`, `NEXT_STEPS.md`, `CHANGELOG.md` ; publier via `scripts\sync.ps1 push`.

## Règles permanentes

- Mode **APPROVAL** : ne jamais désactiver la passerelle d'approbation, ni accorder
  de permission élevée à un agent sans demande explicite du propriétaire.
- Ne jamais modifier `.env`, `config/local/`, `data/`, `backups/` dans un commit
  (exclus par `.gitignore` — vérifier `git status` avant chaque commit).
- Personnalisations locales : `config/local/*.yaml` (fusionnés au-dessus de `config/`).
- Tests : `cd orchestrator; python -m pytest` (ou dans le conteneur).
- Ne pas prétendre qu'un test cloud valide le fonctionnement sur le HP.
- Après chaque étape importante : mettre à jour `INSTALLATION_STATUS.md`,
  `NEXT_STEPS.md`, `DECISIONS.md` si une décision change, `CHANGELOG.md`, puis commit.

## Repères techniques

- Orchestrateur : `orchestrator/aiorg` (Python 3.12, FastAPI, SQLAlchemy, SDK Anthropic).
- Commandes : `python -m aiorg serve|doctor|selftest|demo|mission|agents|approvals|killswitch|audit-verify|mcp`.
- Pile : `infrastructure/docker/docker-compose.yml` (postgres+pgvector, orchestrator, n8n, cloudflared optionnel).
- Démonstration sans modèle ni réseau : `python -m aiorg demo`.
