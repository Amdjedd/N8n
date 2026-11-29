# Supervision

v1 volontairement légère (pas de Prometheus/Grafana : sobriété des ressources) :

| Mécanisme | Où |
|---|---|
| Healthchecks Docker (postgres, orchestrator, n8n) | `infrastructure/docker/docker-compose.yml` |
| Redémarrage automatique | `restart: unless-stopped` |
| Surveillance Ollama + orchestrateur → Telegram | workflow `workflows/manager/aiorg-health-monitor.json` |
| Briefing quotidien (coûts, approbations, missions) | workflow `workflows/manager/aiorg-daily-briefing.json` |
| Diagnostic à la demande | `scripts\diagnose.ps1 -SelfTest` |
| Intégrité de l'audit | `python -m aiorg audit-verify` |
| Coûts | `/budget`, `GET /usage` |

Évolution prévue (MASTER_PLAN phase 4) : endpoint de métriques Prometheus.
