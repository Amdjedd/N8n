# Base de données

PostgreSQL 17 + pgvector 0.8.7 (`pgvector/pgvector:0.8.7-pg17`).

- `init/01-init.sh` : exécuté au **premier** démarrage du volume `pgdata` : rôles et
  bases `aiorg` et `n8n` séparés, `REVOKE ALL ... FROM PUBLIC`, extension `vector`.
- Le schéma de l'orchestrateur est créé au démarrage par `orchestrator/aiorg/db.py`
  (tables `agents`, `missions`, `messages`, `memories` + index HNSW cosinus,
  `approvals`, `usage`, `audit_log`, `system_state`).
- Port non publié sur l'hôte (accès : `docker compose exec postgres psql -U <POSTGRES_USER>`).
- Sauvegarde/restauration : `scripts\backup.ps1`, `scripts\restore.ps1`.
