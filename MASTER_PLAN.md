# Master Plan — AI Agent Infrastructure

## Vision

Une organisation virtuelle d'agents IA au service d'un ingénieur cybersécurité :
un Manager qui délègue, des spécialistes qui collaborent, se contredisent et se
corrigent, une mémoire qui capitalise, et un propriétaire qui garde la main sur
toute action sensible — depuis son iPhone, via Telegram.

Principes : **local d'abord**, **sécurité par construction** (l'IA propose, la
politique filtre, l'humain décide), **traçabilité totale**, **coûts plafonnés**,
**simplicité de déploiement** (un script, un `docker compose`).

## Organisation

| Département | Actifs (v1) | Catalogue activable (`/activate <id>`) |
|---|---|---|
| Direction | `manager` | — |
| Cybersécurité | `cyber-expert`, `network-expert` | SOC/SIEM, EDR/XDR, Linux/Kali, Active Directory, Pentest, Red Team, Blue Team, Forensic, Réponse à incident, Cloud Security, Automatisation SOC |
| Développement | `dev-expert` | Architecte, Python, JavaScript, Web, API, MCP, Docker, DevOps, Bases de données |
| Business | — | Stratégie, Marché, Marketing, SEO, Acquisition, Prospection, Automatisation commerciale, Finance, Monétisation |
| Recherche | — | Documentaliste, Analyste technique, Vérificateur de sources, Concurrence, Veille, Rédacteur |

Création libre de nouveaux spécialistes : `/create <description>` (permissions sûres forcées).

## Architecture retenue (résumé)

Orchestrateur Python dédié (agents, débats, mémoire, approbation) + n8n
(automatisations, exécution des actions approuvées) + PostgreSQL/pgvector +
Ollama natif + Claude en escalade. Détails : [ARCHITECTURE.md](ARCHITECTURE.md),
justifications : [DECISIONS.md](DECISIONS.md).

## Feuille de route

### Phase 1 — Noyau (réalisée dans le cloud, à valider sur le HP)
- [x] Manager, 3 spécialistes, protocole de communication, questions inter-agents
- [x] Débats bornés, détection de contradictions, arbitrage, seconde consultation
- [x] Mémoire individuelle/collective (pgvector)
- [x] Approbation, permissions, audit chaîné, arrêt d'urgence, plafonds de coûts
- [x] Ollama, Claude, Telegram, API, MCP, CLI
- [x] Docker Compose, workflows n8n, scripts Windows, tests automatisés

### Phase 2 — Mise en service sur le HP
- [ ] Installation, choix et téléchargement des modèles (validés par le propriétaire)
- [ ] Bot Telegram réel, premier débat réel, calibrage des limites (durées CPU)
- [ ] Adaptation de `lab_scope` au laboratoire (Kali, OPNsense, Wazuh)

### Phase 3 — Capacités opérationnelles
- [ ] Branches d'exécution n8n réelles : SSH vers VM de lab, API OPNsense (alias de blocage), API Wazuh
- [ ] Intégration Wazuh → n8n (script d'intégration personnalisé)
- [ ] Outils de lecture pour agents (recherche Wazuh, lecture de configurations) via MCP clients, derrière la passerelle
- [ ] Activation progressive du catalogue (SOC/SIEM, AD, Forensic, IR)

### Phase 4 — Maturité
- [ ] Reprise de mission après redémarrage (évaluer LangGraph — ADR-002)
- [ ] Tableau de bord (missions, coûts, approbations) ; métriques Prometheus
- [ ] Évaluation qualité des agents (jeux de cas SOC/pentest de référence)
- [ ] Sauvegarde planifiée (tâche Windows) et test de restauration périodique
