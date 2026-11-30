# Changelog

Format : [Keep a Changelog](https://keepachangelog.com/fr/1.1.0/) · versionnement sémantique.

## [0.2.1] — 2026-11-30 — première installation réelle sur le HP

### Corrigé (défauts invisibles dans le cloud, révélés sous Windows / services réels)
- `install.ps1` : le rapport final était vidé par le réimport de `Common.psm1` dans les sous-scripts
  (rapport « 0 échec » et code 0 malgré des FAIL). Sous-scripts exécutés en processus enfant
  (`Invoke-AiorgScript`), aussi dans `backup`, `restore`, `update`, `sync`.
- `verify-backup.ps1` : sous PowerShell 5.1, `@(... | ConvertFrom-Json).Count` valait 1 → toute
  sauvegarde échouait (« 1 workflow < 4 attendus »).
- Accents corrompus dans les journaux des tâches planifiées (sortie native décodée en OEM 850) et
  dans `status.ps1` (lecture ANSI de fichiers UTF-8).
- Manifeste : liste des images Docker (`compose images --format` n'accepte que `table|json`).
- Alertes Windows : la source `AIORG` exige une création administrateur unique ; l'échec n'est plus
  silencieux (`status.ps1`, `register-tasks.ps1` le signalent avec la commande à exécuter).
- Telegram : le bot ne recevait **aucun** message (conflit du paramètre `timeout` de `getUpdates`
  avec le délai HTTP) ; les autres appels n'avaient plus de délai HTTP (`timeout=None`).
- `/show` et `/report` sans identifiant : dernière mission au lieu de « Mission introuvable ».
- Autotest `--live` : faux négatif avec les modèles « thinking » (qwen3) ; `diagnose.ps1` nomme le
  sous-test en échec et renvoie un code de sortie non nul.

### Ajouté
- Tests de régression (Telegram long polling, `/show` sans identifiant) : 102 tests.

## [0.2.0] — 2026-11-29

### Ajouté
- Sauvegardes GFS (7/4/6) : `backup.ps1` réécrit (dumps cohérents, exports n8n et agents, `.env`
  chiffré DPAPI, manifeste SHA-256, copie externe, verrou, journalisation, alertes).
- `verify-backup.ps1` (intégrité, lisibilité des dumps, restauration de test isolée) ;
  `restore.ps1` (test par défaut ; production en une transaction, sauvegarde préalable).
- `register-tasks.ps1` (démarrage automatique, sauvegarde quotidienne, test de restauration
  hebdomadaire), `status.ps1` (état de tous les composants), `sync.ps1` (status/pull/push/identity).
- CLI : `python -m aiorg stats`, `agents export-all`.
- Profils `local-reasoning` et candidats DeepSeek ; détection Intel Arc dans `install.ps1`.

### Modifié
- Historique Git réattribué à Amdjedd (adresse noreply), mention de co-auteur retirée.
- Chemins des scripts compatibles Windows/Linux ; `Invoke-Native` tolère une commande absente.
- `update.ps1` : sauvegarde manuelle `pre-update` avant mise à jour ; `install.ps1` : sauvegarde
  initiale, test de restauration et tâches planifiées.

### Corrigé
- Restauration en production : l'extension `vector` (propriété du superutilisateur) n'est plus
  supprimée par `pg_restore --clean --role=…`.
- Export des agents : `docker cp` ne lit pas un tmpfs → export dans le volume de données.

## [0.1.0] — 2026-11-29

### Ajouté
- Orchestrateur `aiorg` : Manager (planification explicite/LLM/heuristique, synthèse,
  arbitrage, seconde consultation), moteur de consultation et de débat borné,
  bus de messages typés persisté et ordonné.
- Spécialistes : `cyber-expert`, `network-expert`, `dev-expert` ; catalogue de 35
  spécialistes activables ; fabrique de spécialistes dynamique (permissions sûres forcées).
- Mémoire individuelle et collective (PostgreSQL + pgvector HNSW ; repli SQLite/lexical).
- Routage des modèles : profils, chaînes de secours Ollama/Claude, escalade par complexité,
  `local_only`, circuit breaker, budgets par mission, plafond journalier.
- Approbation : politique YAML, périmètre lab, motifs destructeurs, codes de confirmation,
  expiration, exécuteurs dry-run et n8n (HMAC), gestionnaires internes (création d'agent,
  écriture en mémoire collective).
- Audit à chaînage SHA-256, arrêt d'urgence, masquage des secrets.
- Interfaces : Telegram (polling/webhook, langage naturel FR, boutons), API REST, CLI, serveur MCP.
- Infrastructure : Docker Compose (PostgreSQL 17 + pgvector 0.8.7, n8n 2.49.8, orchestrateur
  durci, cloudflared optionnel) ; 4 workflows n8n.
- Scripts Windows : install, update, start, stop, backup, restore, diagnose.
- 102 tests automatisés (dont 2 d'intégration PostgreSQL) ; CI GitHub Actions.
- Documentation : architecture, décisions, sécurité, procédure HP, Telegram, modèles, n8n, exploitation.
