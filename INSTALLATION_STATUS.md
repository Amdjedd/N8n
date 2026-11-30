# État d'installation et d'avancement

Dernière mise à jour : 2026-11-30 (v0.2.1, installation HP) · Branche : `claude/ai-agent-infrastructure-f4k8j8`
Dépôt : `https://github.com/Amdjedd/N8n`

## Synthèse

| Élément | Développé | Testé dans le cloud | Testé sur le HP |
|---|---|---|---|
| Orchestrateur (Manager, spécialistes, bus, débats) | ✅ | ✅ pytest + démo | ✅ missions réelles Ollama |
| Mémoire PostgreSQL + pgvector | ✅ | ✅ PostgreSQL 17 / pgvector 0.8.7 réels | ✅ recherche vectorielle nomic-embed-text, /validate |
| Approbation, permissions, audit, arrêt d'urgence | ✅ | ✅ | ✅ passerelle réelle + bouton Telegram |
| Routage Ollama | ✅ | ⚠ transport simulé uniquement (pas d'Ollama dans le cloud) | ✅ qwen3:8b / qwen3:30b-a3b, iGPU |
| Routage Claude | ✅ | ⚠ client simulé uniquement (pas de clé API) | ⏸ clé non configurée (choix du propriétaire) |
| Telegram | ✅ | ⚠ API simulée (pas de jeton) | ✅ après correctif du long polling |
| API REST | ✅ | ✅ | ✅ |
| Serveur MCP | ✅ | ✅ réel via `docker exec -i` | ❌ non testé |
| Pile Docker (postgres, orchestrator, n8n) | ✅ | ✅ démarrage, santé, redémarrage | ✅ |
| Workflows n8n | ✅ | ✅ import + publication (n8n 2.49.8) ; exécuteur HMAC et alerte Wazuh testés de bout en bout | ✅ import + publication ; exécuteur HMAC non testé (dry-run) |
| Scripts PowerShell | ✅ | ⚠ syntaxe (parseur PowerShell 7.4) ; backup/verify/restore/status **exécutés** sous PowerShell 7.4 Linux contre la vraie pile ; **non exécutés sous Windows** | ✅ sous PowerShell 5.1 après 8 correctifs |
| Sauvegardes GFS 7/4/6 + copie externe | ✅ | ✅ sauvegarde, promotions, rotation, copie externe, détection d'altération | ✅ DPAPI, Planificateur de tâches, alertes ; copie externe non configurée |
| Restauration de test isolée | ✅ | ✅ comptages identiques au manifeste, chaîne d'audit intègre, environnement nettoyé | ✅ |
| Restauration en production | ✅ | ✅ donnée postérieure annulée, propriétaires et extension pgvector préservés | ❌ non testée (destructive) |
| Persistance (restart, recréation, nouvelle image, arrêt du démon Docker) | ✅ | ✅ aucune perte (agents, missions, messages, mémoires, workflows n8n) | ✅ y compris redémarrage de Windows |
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

## Non validé (après l'installation HP du 2026-11-30)

- Appel réel à l'API Anthropic (clé non configurée par choix du propriétaire).
- Serveur MCP depuis Claude Code sur le HP ; exécution réelle via le workflow n8n (`AIORG_EXECUTOR=n8n`).
- Restauration en production ; copie externe des sauvegardes (`AIORG_BACKUP_SECONDARY` vide).
- Vérification indépendante : code présent mais jamais déclenchée par le Manager.
- PSScriptAnalyzer.

## Installation HP

| Date | Version (commit) | Résultat | Rapport |
|---|---|---|---|
| 2026-11-30 | 785769e → correctifs 01a16b0…(v0.2.1) | **installé et validé** (13/14 points, Claude non configuré par choix) | `reports\install-report-20261130-100645.md` (local), section ci-dessous |

### Machine et composants (mesurés)

HP ZBook 8 G1i 16" · Windows 11 Pro build 26300 · Intel Core Ultra 7 255H (16 cœurs) · 63,4 Go RAM ·
Intel Arc Pro 140T intégré · SSD 954 Go · WSL2 · Docker Desktop 4.100.1 (moteur 29.9.3, Compose v5.7.1) ·
Ollama 0.40.19 (`OLLAMA_IGPU_ENABLE=1`, ADR-017) · Git 2.56.1 · GitHub CLI 2.106.0 · PowerShell 5.1 et 7.6.
WSL2, Docker Desktop, Ollama et GitHub CLI étaient **absents** : installés le 2026-11-30.
Modèles : `qwen3:8b`, `qwen3:30b-a3b`, `nomic-embed-text` (mesures : `documentation\MODELS.md` §6 bis).

### Validation finale (preuve réelle sur le HP)

| # | Point | Résultat | Preuve |
|---|---|---|---|
| 1 | Ollama démarre | ✅ | API 0.40.19 après redémarrage de Windows, iGPU détecté (Vulkan) |
| 2 | Modèles répondent | ✅ | 3 essais × 2 prompts par modèle, `ollama ps` = `100% GPU` |
| 3 | Orchestrateur ↔ Ollama | ✅ | `host.docker.internal:11434` depuis le conteneur ; autotest `ollama_generation` |
| 4 | PostgreSQL conserve les données | ✅ | comptages identiques après restart, recréation et redémarrage Windows |
| 5 | n8n conserve ses workflows | ✅ | 4 workflows actifs après chaque redémarrage ; compte propriétaire créé |
| 6 | Le Manager répond | ✅ | planification, synthèse, rapports (missions réelles sur Ollama) |
| 7 | Les spécialistes communiquent | ✅ | débat réel : 3 questions/réponses, 3 corrections, 8 contestations sur 2 tours |
| 8 | Consultations | ✅ | consultation réelle (API et Telegram) `completed` |
| 9 | L'approbation bloque | ✅ | hors lab refusé (non approuvable), lab en attente, `rm -rf` critical, agent ne peut pas approuver, code exigé |
| 10 | Telegram | ✅ | `/health`, `/agents`, consultation, création, `/status`, `/show`, `/stop`, bouton ✅ (#3, dry-run) |
| 11 | Sauvegardes automatiques | ✅ | tâche `\AIORG\Backup` LastTaskResult=0, promotions GFS, SHA-256, DPAPI déchiffrable |
| 12 | Restauration de test | ✅ | `aiorg-restoretest-*` : comptages = manifeste, audit intègre, environnement supprimé, production intacte |
| 13 | Redémarrage sans perte | ✅ | `compose restart`, `up -d --force-recreate`, redémarrage réel de Windows (Autostart = 0) |
| 14 | Synchronisation GitHub | ✅ | `sync.ps1 push` de 6 commits réels, identité Amdjedd |
| — | Claude | ⏸ | non configuré (décision du propriétaire, à faire plus tard) |
| — | Vérification indépendante | ❌ | implémentée (`ConsultationEngine.verify`) mais jamais appelée par le Manager |
