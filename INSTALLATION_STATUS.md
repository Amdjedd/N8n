# État d'installation et d'avancement

Dernière mise à jour : 2026-11-29 (v0.2.0) · Branche : `claude/ai-agent-infrastructure-f4k8j8`
Dépôt : `https://github.com/Amdjedd/N8n`

## Synthèse

| Élément | Développé | Testé dans le cloud | Testé sur le HP |
|---|---|---|---|
| Orchestrateur (Manager, spécialistes, bus, débats) | ✅ | ✅ pytest + démo | ❌ |
| Mémoire PostgreSQL + pgvector | ✅ | ✅ PostgreSQL 17 / pgvector 0.8.7 réels | ❌ |
| Approbation, permissions, audit, arrêt d'urgence | ✅ | ✅ | ❌ |
| Routage Ollama | ✅ | ⚠ transport simulé uniquement (pas d'Ollama dans le cloud) | ❌ |
| Routage Claude | ✅ | ⚠ client simulé uniquement (pas de clé API) | ❌ |
| Telegram | ✅ | ⚠ API simulée (pas de jeton) | ❌ |
| API REST | ✅ | ✅ | ❌ |
| Serveur MCP | ✅ | ✅ réel via `docker exec -i` | ❌ |
| Pile Docker (postgres, orchestrator, n8n) | ✅ | ✅ démarrage, santé, redémarrage | ❌ |
| Workflows n8n | ✅ | ✅ import + publication (n8n 2.49.8) ; exécuteur HMAC et alerte Wazuh testés de bout en bout | ❌ |
| Scripts PowerShell | ✅ | ⚠ syntaxe (parseur PowerShell 7.4) ; backup/verify/restore/status **exécutés** sous PowerShell 7.4 Linux contre la vraie pile ; **non exécutés sous Windows** | ❌ |
| Sauvegardes GFS 7/4/6 + copie externe | ✅ | ✅ sauvegarde, promotions, rotation, copie externe, détection d'altération | ❌ (DPAPI, Planificateur de tâches) |
| Restauration de test isolée | ✅ | ✅ comptages identiques au manifeste, chaîne d'audit intègre, environnement nettoyé | ❌ |
| Restauration en production | ✅ | ✅ donnée postérieure annulée, propriétaires et extension pgvector préservés | ❌ |
| Persistance (restart, recréation, nouvelle image, arrêt du démon Docker) | ✅ | ✅ aucune perte (agents, missions, messages, mémoires, workflows n8n) | ❌ |
| Identité Git | ✅ | ✅ 5 commits réattribués à Amdjedd (noreply), vérifié sur GitHub | — |

## Validé dans l'environnement cloud (Linux, Docker 29)

- `pytest` : **100 tests réussis**, + 2 tests d'intégration PostgreSQL/pgvector réussis.
- Sauvegarde réelle (0,15 Mo de données de test) : 11 fichiers, manifeste SHA-256 ; restauration
  isolée : agents 5, missions 2, messages 23, mémoires 6, approbations 1, audit 14, workflows n8n 4 = manifeste.
- Mission de débat complète : 19 messages (tâches, réponses, question/réponse
  inter-agents, correction, contestation, revues sur 2 tours, proposition d'action, rapport).
- Pile Docker : 3 services `healthy`, autotest (`selftest`) dans le conteneur sur PostgreSQL.
- Chaîne d'exécution : approbation (code) → webhook n8n signé HMAC → rejet des
  signatures invalides → compte rendu signé enregistré.
- Workflow Wazuh : alerte niveau 12 → mission `local_only` ; niveau 3 et jeton invalide ignorés.

## Non validé (dépend du HP)

- Exécution des scripts sous Windows PowerShell 5.1 / Docker Desktop / WSL2.
- Accès `host.docker.internal:11434` vers Ollama natif.
- Inférence réelle Ollama (performances CPU), embeddings `nomic-embed-text`.
- Appel réel à l'API Anthropic (sorties structurées + repli serveur).
- Bot Telegram réel (polling, boutons inline).
- PSScriptAnalyzer (PSGallery inaccessible depuis le cloud).
- Noms/tailles exacts des modèles DeepSeek/Qwen3 et accélération Intel Arc/Vulkan (`ollama.com` inaccessible depuis le cloud).
- Planificateur de tâches, DPAPI, démarrage automatique après redémarrage de Windows.

## Installation HP

_À compléter par Claude Code sur le HP (procédure : CLAUDE.md)._

| Date | Version (commit) | Résultat | Rapport |
|---|---|---|---|
| — | — | non installé : le HP n'est pas encore relié à la session (Remote Control) | — |
