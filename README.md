# AI Agent Infrastructure

Organisation virtuelle d'agents IA spécialisés, pilotée depuis Telegram :
un **Manager** reçoit les demandes, sélectionne des spécialistes, les fait
**communiquer, se questionner, débattre et se corriger**, arbitre les
contradictions, produit un rapport consolidé et **soumet toute action
sensible à l'approbation explicite** du propriétaire.

Conçu pour un poste unique Windows 11 (64 Go RAM, Intel) : **local d'abord**
(Ollama), **Claude** pour le raisonnement complexe, coûts plafonnés,
traçabilité complète.

> État : noyau fonctionnel développé et testé dans l'environnement cloud
> (voir [INSTALLATION_STATUS.md](INSTALLATION_STATUS.md)). **Non encore
> installé ni testé sur le HP.**

## Fonctionnalités

| Domaine | Implémentation |
|---|---|
| Manager | planification (explicite → LLM → heuristique), délégation, synthèse, arbitrage, seconde consultation |
| Approbations | cycle durable décision → exécution → statut de mission, empreinte de l'action, idempotence, reprise après redémarrage, détection des VM du lab indisponibles ([APPROVALS.md](documentation/APPROVALS.md)) |
| Laboratoire | sondes applicatives, relevés réels Wazuh et OPNsense **en lecture seule** transmis aux missions, `/observe` ([LAB.md](documentation/LAB.md)) |
| Vérification indépendante | agent `verifier` à contexte isolé et auteurs anonymisés, verdict par affirmation, corrections demandées aux auteurs, revérification, rapport obligatoire pour le Manager ([VERIFICATION.md](documentation/VERIFICATION.md)) |
| Communication | bus de messages typés persistés : tâche, réponse, question/réponse inter-agents, contestation, revue, vérification, correction, décision, rapport |
| Débats | tours bornés, arrêt à convergence (plus de contestation), détection d'écart de confiance |
| Limites | tours, messages, appels, tokens, coût par mission, durée, plafond de dépenses journalier |
| Spécialistes | noyau : cybersécurité, réseau/firewall, développement ; catalogue de 35 experts activables ; création dynamique |
| Mémoire | individuelle + collective (résultats validés par le propriétaire), PostgreSQL + pgvector |
| Routage IA | profils → chaîne de secours Ollama/Claude, escalade par complexité, `local_only`, circuit breaker |
| Approbation | politique YAML, périmètre lab, motifs destructeurs, codes de confirmation, expiration, exécuteur dry-run ou n8n signé HMAC |
| Sécurité | permissions par agent (jamais auto-élevées), audit chaîné SHA-256, arrêt d'urgence, secrets hors Git |
| Interfaces | Telegram (langage naturel FR + commandes), API REST, CLI, serveur MCP, console graphique du workflow global ([WORKFLOW.md](documentation/WORKFLOW.md)) |
| Automatisations | n8n : exécuteur d'actions approuvées, alerte Wazuh → mission SOC locale, briefing, surveillance |

## Démarrage rapide (HP Windows 11)

```powershell
git clone --branch claude/ai-agent-infrastructure-f4k8j8 https://github.com/Amdjedd/N8n.git C:\AI-Infrastructure
cd C:\AI-Infrastructure
powershell -ExecutionPolicy Bypass -File .\scripts\install.ps1
```

Procédure détaillée et dépannage : [documentation/INSTALL_HP.md](documentation/INSTALL_HP.md).

Essai immédiat sans modèle ni réseau (n'importe quelle machine avec Python 3.11+) :

```bash
cd orchestrator && pip install -e . && python -m aiorg demo
```

## Exemples Telegram

```
Lance une analyse de sécurité du serveur web du lab
Consulte l'expert réseau : faut-il isoler le VLAN Wazuh ?
Fais débattre trois spécialistes sur l'exposition SSH
Crée-moi un spécialiste en sécurité Active Directory
Montre-moi les agents disponibles
Quel est l'état des projets ?
Arrête la mission
Approuve cette action        (ou bouton ✅ sous la demande)
/killswitch                  (arrêt d'urgence)
```

## Structure

```
├── CLAUDE.md                 instructions pour Claude Code (procédure HP)
├── MASTER_PLAN.md            vision et feuille de route
├── ARCHITECTURE.md           architecture technique détaillée
├── DECISIONS.md              décisions techniques (ADR)
├── INSTALLATION_STATUS.md    fait / en cours / à faire
├── NEXT_STEPS.md             prochaines actions
├── SECURITY.md               modèle de menace et contrôles
├── config/                   models.yaml, policy.yaml, limits.yaml (+ local/ non versionné)
├── agents/                   Manager, spécialistes (YAML), catalog.yaml, templates/
├── orchestrator/             paquet Python aiorg + tests + Dockerfile
│   └── aiorg/
│       ├── manager/          Manager, consultation & débat, vérification indépendante, rapport
│       ├── communication/    bus de messages
│       ├── routing/          routeur + fournisseurs Ollama / Claude / mock
│       ├── approval/         permissions, politique, file d'approbation, exécuteurs
│       ├── memory/           mémoire individuelle/collective, embeddings
│       ├── registry/         registre dynamique, fabrique de spécialistes
│       ├── agents/           runtime des spécialistes
│       ├── integrations/     telegram/, mcp/
│       ├── ui/               console de supervision (workflow global, trace)
│       └── api/              API REST FastAPI
├── infrastructure/           docker/ (compose), database/ (init), n8n/, monitoring/
├── workflows/                workflows n8n (approval/, agents/, manager/)
├── scripts/                  install, update, start, stop, backup, restore, diagnose (.ps1)
└── documentation/            INSTALL_HP, TELEGRAM, AGENTS, PROTOCOL, VERIFICATION, WORKFLOW, MODELS, N8N, OPERATIONS
```

## Commandes d'exploitation

| Action | Commande |
|---|---|
| Démarrer | `scripts\start.ps1` |
| Arrêter (données conservées) | `scripts\stop.ps1` · urgence : `scripts\stop.ps1 -Emergency` |
| Mettre à jour depuis GitHub | `scripts\update.ps1` |
| Sauvegarder / restaurer | `scripts\backup.ps1` · `scripts\restore.ps1 -Archive <zip>` |
| Diagnostiquer | `scripts\diagnose.ps1 -SelfTest` |
| Console graphique | `scripts\ui.ps1 -CopyToken` → `http://127.0.0.1:8800/ui` |
| Tests | `docker compose ... exec orchestrator python -m aiorg selftest --live` |

## Licence

Usage personnel. Aucun secret ni donnée personnelle n'est versionné.
