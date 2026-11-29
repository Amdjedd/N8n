# n8n

- Image : `n8nio/n8n:${N8N_VERSION}` (2.49.8 par défaut, épinglée dans `.env`).
- Données : volume Docker `n8n_data` (+ base PostgreSQL `n8n`).
- Workflows versionnés : `../../workflows/` (montés en lecture seule dans `/workflows`).
- Documentation : `../../documentation/N8N.md`.

Mise à jour de version : modifier `N8N_VERSION` dans `.env` après lecture des notes
de version n8n, sauvegarder (`scripts\backup.ps1`), puis `scripts\update.ps1`.
