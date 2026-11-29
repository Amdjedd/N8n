#!/bin/bash
# Initialisation PostgreSQL (exécuté UNE SEULE FOIS, au premier démarrage
# du volume pgdata). Crée deux rôles et deux bases isolés (moindre privilège) :
#   - aiorg : orchestrateur (+ extension pgvector)
#   - n8n   : automatisations
set -euo pipefail

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
  -v aiorg_db="$AIORG_DB_NAME" -v aiorg_user="$AIORG_DB_USER" -v aiorg_pw="$AIORG_DB_PASSWORD" \
  -v n8n_db="$N8N_DB_NAME" -v n8n_user="$N8N_DB_USER" -v n8n_pw="$N8N_DB_PASSWORD" <<'EOSQL'
CREATE ROLE :"aiorg_user" LOGIN PASSWORD :'aiorg_pw';
CREATE DATABASE :"aiorg_db" OWNER :"aiorg_user";
REVOKE ALL ON DATABASE :"aiorg_db" FROM PUBLIC;

CREATE ROLE :"n8n_user" LOGIN PASSWORD :'n8n_pw';
CREATE DATABASE :"n8n_db" OWNER :"n8n_user";
REVOKE ALL ON DATABASE :"n8n_db" FROM PUBLIC;
EOSQL

# pgvector doit être créé par un superutilisateur
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$AIORG_DB_NAME" \
  -c "CREATE EXTENSION IF NOT EXISTS vector;"

echo "aiorg: bases '$AIORG_DB_NAME' et '$N8N_DB_NAME' initialisées"
