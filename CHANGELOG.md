# Changelog

Format : [Keep a Changelog](https://keepachangelog.com/fr/1.1.0/) · versionnement sémantique.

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
