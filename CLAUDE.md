# Instructions pour Claude Code — AI Agent Infrastructure

Ce dépôt contient l'organisation multi-agents IA personnelle du propriétaire
(ingénieur cybersécurité). Machine d'exécution finale : **PC HP Windows 11,
64 Go RAM, Intel, Ollama natif, Docker Desktop**. Chemin cible :
`C:\AI-Infrastructure`. Langue de travail : **français**, style technique.

Avant toute action, lire : `INSTALLATION_STATUS.md`, `NEXT_STEPS.md`,
`DECISIONS.md`, `SECURITY.md`.

## Procédure « MON HP EST CONNECTÉ. RÉCUPÈRE LE PROJET GITHUB ET INSTALLE MON INFRASTRUCTURE. »

Exécuter **sur le HP** (PowerShell), dans cet ordre, en rendant compte à chaque étape :

1. **Vérifier l'environnement** : `$PSVersionTable`, `Get-CimInstance Win32_OperatingSystem`,
   `docker version`, `ollama --version`, `ollama list`, `git --version`.
   Ne jamais télécharger de modèle Ollama sans accord explicite du propriétaire.
2. **Récupérer le projet** :
   - absent : `git clone --branch claude/ai-agent-infrastructure-f4k8j8 https://github.com/Amdjedd/N8n.git C:\AI-Infrastructure`
   - présent : `powershell -ExecutionPolicy Bypass -File C:\AI-Infrastructure\scripts\update.ps1`
3. **Lire la documentation** : `README.md`, `ARCHITECTURE.md`, `documentation\INSTALL_HP.md`.
4. **Installer en mode non interactif** (Claude Code ne peut pas répondre aux saisies masquées) :
   `powershell -ExecutionPolicy Bypass -File C:\AI-Infrastructure\scripts\install.ps1 -NonInteractive`
   Les secrets internes (mots de passe PostgreSQL, jetons API, HMAC, clé n8n) sont générés localement.
5. **Secrets du propriétaire** : demander au propriétaire d'ouvrir lui-même
   `notepad C:\AI-Infrastructure\.env` et de renseigner `TELEGRAM_BOT_TOKEN`,
   `TELEGRAM_ALLOWED_USER_IDS`, et optionnellement `ANTHROPIC_API_KEY`.
   **Ne jamais demander, afficher, journaliser ou committer un secret.** Puis `scripts\start.ps1`.
6. **Modèles** : présenter la sortie d'`ollama list` et les recommandations de
   `documentation\MODELS.md` ; ne lancer `ollama pull` qu'après validation.
7. **Vérifier** : `scripts\diagnose.ps1 -SelfTest` ; tester depuis Telegram `/health`,
   `/agents`, une consultation, un débat, une approbation.
8. **Rapport** : synthétiser `reports\install-report-*.md` (non versionné), puis mettre à
   jour la section « Installation HP » de `INSTALLATION_STATUS.md` et `NEXT_STEPS.md`,
   committer et pousser (aucun secret, aucune donnée personnelle).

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
