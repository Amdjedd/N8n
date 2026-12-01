"""Topologie du grand workflow global (ADR-019).

Chaque bloc correspond à un élément RÉEL de l'infrastructure :
  - `code` : références vérifiées par les tests
      « py:module:Objet.attribut » (importable) ou « file:chemin » (fichier du dépôt) ;
  - `status` : calculé en direct par des sondes réelles (base, Ollama, n8n, Telegram,
    approbations, audit, signaux des scripts de sauvegarde) — jamais simulé ;
  - `impl` : « implemented » (code présent), « partial » (présent mais non validé
    ou désactivé par choix), « planned » (non implémenté, affiché comme tel).

Les agents spécialistes sont ajoutés dynamiquement depuis le registre.
"""
from __future__ import annotations

import logging
import os
import socket
import threading
import time
from typing import Any

from ..utils.text import truncate

log = logging.getLogger("aiorg.ui")

# Zones (ordre logique gauche -> droite ; I = bande de supervision en bas)
ZONES: list[dict[str, Any]] = [
    {"id": "A", "label": "A · Entrée & communication", "x": 20, "y": 60, "w": 470, "h": 640},
    {"id": "H1", "label": "H · n8n — déclencheurs", "x": 20, "y": 730, "w": 470, "h": 390},
    {"id": "B", "label": "B · Orchestration", "x": 520, "y": 60, "w": 470, "h": 640},
    {"id": "C", "label": "C · Système multi-agents", "x": 1020, "y": 60, "w": 560, "h": 1060},
    {"id": "D", "label": "D · Intelligence artificielle (Ollama)", "x": 1610, "y": 60, "w": 690, "h": 640},
    {"id": "E", "label": "E · Mémoire (PostgreSQL + pgvector)", "x": 1610, "y": 730, "w": 690, "h": 390},
    {"id": "F", "label": "F · Vérification indépendante", "x": 2330, "y": 60, "w": 480, "h": 640},
    {"id": "B2", "label": "B · Synthèse & rapport (Manager)", "x": 2840, "y": 60, "w": 270, "h": 640},
    {"id": "G", "label": "G · Sécurité & approbation humaine", "x": 3140, "y": 60, "w": 500, "h": 640},
    {"id": "H2", "label": "H · n8n — exécution", "x": 3670, "y": 60, "w": 300, "h": 640},
    {"id": "I", "label": "I · Supervision & persistance", "x": 520, "y": 1150, "w": 3450, "h": 270},
]


def _n(id_: str, zone: str, x: int, y: int, label: str, sub: str, kind: str, code: list[str], desc: str,
       impl: str = "implemented", steps: list[str] | None = None) -> dict[str, Any]:
    return {"id": id_, "zone": zone, "x": x, "y": y, "label": label, "sub": sub, "kind": kind, "code": code,
            "desc": desc, "impl": impl, "steps": steps or []}


NODES: list[dict[str, Any]] = [
    # ---- A. Entrée et communication -------------------------------------------------
    _n("owner", "A", 40, 120, "Propriétaire", "Telegram (mobile/PC)", "external", [],
       "Unique utilisateur autorisé (liste blanche TELEGRAM_ALLOWED_USER_IDS, conversation privée)."),
    _n("telegram_bot", "A", 270, 120, "Bot Telegram", "long polling sortant", "service",
       ["py:aiorg.integrations.telegram.bot:TelegramBot.poll_forever",
        "py:aiorg.integrations.telegram.bot:TelegramBot.handle_update",
        "py:aiorg.integrations.telegram.client:TelegramClient.get_updates"],
       "Reçoit les commandes, renvoie résultats, notifications et demandes d'approbation (boutons). "
       "Connexions HTTPS sortantes uniquement vers api.telegram.org (ADR-009).",
       steps=["getUpdates (long polling 30 s)", "contrôle liste blanche + chat privé", "CommandService.handle",
              "réponse / document", "abonnements : approval.requested, mission.completed, mission.failed, "
              "action.result, owner.notify"]),
    _n("rest_api", "A", 270, 290, "API REST", "FastAPI · 127.0.0.1:8800", "service",
       ["py:aiorg.api.app:create_app"],
       "Interface programmatique (jeton Bearer). Utilisée par n8n, les scripts PowerShell et cette console."),
    _n("mcp_server", "A", 270, 440, "Serveur MCP", "docker exec -i … mcp", "service",
       ["py:aiorg.integrations.mcp.server:main"],
       "Outils MCP pour Claude Code (missions, agents, mémoire) ; aucun outil ne permet d'approuver.",
       impl="partial"),
    _n("claude_code", "A", 40, 440, "Claude Code", "client MCP (optionnel)", "external", [],
       "Client MCP externe ; non testé sur le HP.", impl="partial"),
    _n("notifications", "A", 40, 590, "Notifications", "résultats · alertes", "service",
       ["py:aiorg.integrations.telegram.bot:TelegramBot.notify", "py:aiorg.events:EventBus.publish"],
       "Retour vers le propriétaire : rapport de mission, échec, demande d'approbation, résultat d'action, "
       "alertes n8n et scripts."),
    # ---- H1. n8n déclencheurs ----------------------------------------------------------
    _n("wazuh", "H1", 40, 790, "Wazuh (lab)", "alertes niveau ≥ 10", "external", [],
       "Source externe d'alertes SOC (intégration à configurer côté Wazuh).", impl="partial"),
    _n("n8n_wazuh", "H1", 270, 790, "Alerte Wazuh → mission", "webhook + jeton", "workflow",
       ["file:workflows/agents/aiorg-wazuh-alert-to-mission.json"],
       "Filtre les alertes, crée une mission local_only via POST /missions."),
    _n("n8n_health", "H1", 270, 930, "Surveillance des services", "toutes les 15 min", "workflow",
       ["file:workflows/manager/aiorg-health-monitor.json"],
       "Sonde Ollama et l'orchestrateur (/health) ; alerte en cas d'anomalie."),
    _n("n8n_briefing", "H1", 40, 1000, "Briefing quotidien", "chaque matin", "workflow",
       ["file:workflows/manager/aiorg-daily-briefing.json"],
       "Lit /status puis notifie le propriétaire (/notify)."),
    # ---- B. Orchestration ---------------------------------------------------------------
    _n("commands", "B", 540, 120, "CommandService", "commandes & langage naturel", "module",
       ["py:aiorg.commands:CommandService.handle", "py:aiorg.commands:CommandService.parse"],
       "Interface unifiée Telegram / API : /mission, /consult, /debate, /agents, /approve, /killswitch…"),
    _n("manager_plan", "B", 770, 120, "Manager · analyse & plan", "décomposition, attribution", "module",
       ["py:aiorg.manager.manager:Manager.plan"],
       "Analyse la demande et choisit les spécialistes : explicite > LLM (profil manager) > heuristique.",
       steps=["complexité estimée (sans IA)", "pré-sélection par compétences", "plan JSON (schéma)",
              "filtrage des identifiants invalides", "repli heuristique"]),
    _n("manager_run", "B", 770, 290, "Manager · cycle de mission", "run_mission", "module",
       ["py:aiorg.manager.manager:Manager.run_mission", "py:aiorg.manager.manager:Manager.start_mission"],
       "Coordonne tout le cycle : plan → consultation → questions → débat → vérification indépendante → "
       "synthèse → approbations → rapport.",
       steps=["1 planification", "2 consultation parallèle", "3 questions inter-agents", "4 débat borné",
              "5 vérification indépendante + corrections", "6 synthèse (rapport de vérification obligatoire)",
              "7 seconde consultation (≤ 1)", "8 actions → approbation", "9 rapport + mémoire + notification"]),
    _n("limits", "B", 540, 290, "Limites & budget", "tours, appels, durée, coût", "module",
       ["py:aiorg.budget:MissionBudget.check", "py:aiorg.budget:SpendGuard.allows",
        "file:config/limits.yaml"],
       "Anti-boucle : tours, messages, appels modèle, tokens, coût, durée ; plafond journalier cloud."),
    _n("killswitch", "B", 540, 440, "Arrêt d'urgence", "/killswitch · /resume", "control",
       ["py:aiorg.commands:CommandService.cmd_killswitch", "py:aiorg.communication.bus:MessageBus.ensure_active"],
       "Stoppe immédiatement toute mission et tout appel modèle."),
    _n("resume", "B", 770, 440, "Reprise après redémarrage", "missions longues", "module", [],
       "Non implémentée : une mission interrompue par un redémarrage n'est pas reprise (ADR-002, "
       "réévaluation LangGraph).", impl="planned"),
    _n("factory", "B", 540, 590, "Fabrique d'agents", "/create · catalogue", "module",
       ["py:aiorg.registry.factory:AgentFactory.create_from_request",
        "py:aiorg.registry.factory:AgentFactory.activate_from_catalog", "file:agents/catalog.yaml"],
       "Crée un spécialiste (spécification générée + validée) avec le jeu de permissions sûr uniquement."),
    # ---- C. Multi-agents -------------------------------------------------------------------
    _n("registry", "C", 1040, 120, "Registre des agents", "PostgreSQL · agents/*.yaml", "store",
       ["py:aiorg.registry.registry:AgentRegistry.specialists", "py:aiorg.registry.registry:AgentRegistry.seed_from_dir"],
       "Source de vérité des agents ; permissions modifiables par le propriétaire uniquement."),
    _n("consult", "C", 1040, 290, "Consultation", "tâches parallèles (tour 0)", "module",
       ["py:aiorg.manager.consultation:ConsultationEngine.consult"],
       "Envoie une sous-tâche à chaque spécialiste (2 appels simultanés max) et collecte les réponses."),
    _n("questions", "C", 1040, 440, "Questions inter-agents", "profondeur 1", "module",
       ["py:aiorg.manager.consultation:ConsultationEngine.resolve_questions"],
       "Un agent interroge un collègue ; la réponse déclenche une révision de sa position."),
    _n("debate", "C", 1040, 590, "Débat borné", "revues, contestations", "module",
       ["py:aiorg.manager.consultation:ConsultationEngine.debate"],
       "Tours de revue : contestations sur preuves, accords, convergence ; arrêt sans nouvelle contestation."),
    _n("bus", "C", 1040, 1000, "Bus de messages", "enveloppes typées persistées", "module",
       ["py:aiorg.communication.bus:MessageBus.send", "py:aiorg.models:MessageType"],
       "Toute communication (task, response, question, answer, challenge, review, verify, verification, "
       "correction_request, correction, decision, report) est persistée et rejouable."),
    # ---- D. IA -------------------------------------------------------------------------------
    _n("router", "D", 1630, 290, "Routeur de modèles", "profils + chaînes de secours", "module",
       ["py:aiorg.routing.router:ModelRouter.generate", "file:config/models.yaml"],
       "Premier candidat disponible ; modèles non installés ignorés (jamais téléchargés) ; local_only ; "
       "budget ; circuit breaker (2 échecs ⇒ 120 s).",
       steps=["arrêt d'urgence + budget", "candidats du profil", "local_only ⇒ cloud exclu",
              "modèle installé ?", "coût estimé ≤ budgets (cloud)", "génération", "échec ⇒ candidat suivant"]),
    _n("ollama", "D", 1860, 200, "Ollama natif", "host.docker.internal:11434", "service",
       ["py:aiorg.routing.providers.ollama:OllamaProvider.generate"],
       "Inférence locale Windows (Vulkan, iGPU Intel Arc, ADR-017) ; sorties structurées JSON."),
    _n("claude", "D", 1860, 470, "Claude (API Anthropic)", "externe · optionnel", "service",
       ["py:aiorg.routing.providers.claude:ClaudeProvider.generate"],
       "Modèle externe prévu (Manager, escalade, comparaison) ; ignoré sans clé ; plafond journalier.",
       impl="partial"),
    _n("errors", "D", 1630, 470, "Erreurs & repli", "circuit breaker · NoModelAvailable", "control",
       ["py:aiorg.routing.router:NoModelAvailable", "py:aiorg.manager.manager:Manager.fallback_synthesis"],
       "Fournisseur en échec écarté ; aucune réponse ⇒ mission « failed » notifiée ; synthèse de repli "
       "déterministe si le budget est épuisé."),
    # ---- E. Mémoire -------------------------------------------------------------------------
    _n("memory", "E", 1630, 790, "Mémoire partagée", "individuelle + collective", "module",
       ["py:aiorg.memory.store:MemoryStore.context_for", "py:aiorg.memory.store:MemoryStore.search",
        "py:aiorg.memory.store:MemoryStore.validate"],
       "k souvenirs pertinents (jamais l'historique complet) ; mémoire collective validée par le "
       "propriétaire uniquement."),
    _n("embeddings", "E", 1860, 790, "Embeddings", "nomic-embed-text (768)", "module",
       ["py:aiorg.memory.embeddings:OllamaEmbedder.embed"],
       "Vecteurs pour la recherche sémantique ; repli lexical (hashing) si le modèle manque."),
    _n("postgres", "E", 1630, 960, "PostgreSQL 17", "missions, messages, audit", "store",
       ["py:aiorg.db:Database.init_schema", "file:infrastructure/docker/docker-compose.yml"],
       "Agents, missions, messages, mémoires, approbations, usage, audit ; volume aiorg_pgdata."),
    _n("pgvector", "E", 1860, 960, "pgvector", "HNSW · cosinus", "store",
       ["py:aiorg.db:EmbeddingType"],
       "Recherche vectorielle dans la même base transactionnelle (ADR-003)."),
    _n("history", "E", 2090, 960, "Historique des missions", "rapports, trace", "store",
       ["py:aiorg.manager.manager:Manager.list_missions", "py:aiorg.communication.bus:MessageBus.history"],
       "Missions, rapports Markdown, conversations complètes (/show, /report, cette console)."),
    # ---- F. Vérification indépendante ----------------------------------------------------------
    _n("verify_engine", "F", 2350, 120, "ConsultationEngine.verify", "contexte isolé, anonymisé", "module",
       ["py:aiorg.manager.consultation:ConsultationEngine.verify",
        "py:aiorg.manager.verification:VerificationEngine.extract_claims",
        "py:aiorg.manager.verification:VerificationEngine.build_prompt"],
       "Extrait les affirmations atomiques, anonymise les auteurs, joint le référentiel VALIDÉ ; ni plan, "
       "ni synthèse, ni scores de confiance.",
       steps=["affirmations : conclusions + constats", "auteurs → Analyste A, B…",
              "références citées + désaccords non résolus", "référentiel validé (mémoire validée)",
              "appel borné (timeout)"]),
    _n("verifier", "F", 2580, 120, "Vérificateur indépendant", "agent système · profil verification", "agent",
       ["file:agents/verification/verifier.yaml", "py:aiorg.manager.verification:VERIFIER_PROTOCOL"],
       "Agent d'analyse : vérifie chaque affirmation (vérifiée / contestée / incorrecte / non vérifiable ; "
       "fait / hypothèse), contradictions, informations manquantes. Aucune action, aucune approbation, "
       "aucune permission élevée possible."),
    _n("guards", "F", 2350, 290, "Garde-fous + arbitrage", "anti-complaisance, arbitrage aveugle", "control",
       ["py:aiorg.manager.verification:VerificationEngine.normalize",
        "py:aiorg.manager.verification:VerificationEngine.arbitrate"],
       "« Vérifiée » sans preuve ⇒ non vérifiable ; non examinée ⇒ non vérifiable ; incorrecte sans "
       "correction ⇒ contestée ; référence précise citée de mémoire signalée ; ARBITRAGE AVEUGLE de chaque "
       "verdict « incorrecte » (versions A/B, ordre aléatoire) avant toute correction : une objection non "
       "confirmée n'est jamais imposée à l'auteur."),
    _n("corrections", "F", 2580, 290, "Corrections & revérification", "≤ 3 auteurs, 1 tour", "module",
       ["py:aiorg.manager.consultation:ConsultationEngine.request_corrections",
        "py:aiorg.agents.runtime:SpecialistAgent.correct"],
       "Le Manager renvoie les objections à l'auteur ; position révisée ou maintenue avec preuve ; "
       "revérification limitée aux auteurs corrigés."),
    _n("vreport", "F", 2465, 470, "Rapport de vérification", "au Manager (obligatoire)", "store",
       ["py:aiorg.manager.verification:VerificationReport", "py:aiorg.manager.verification:render_for_manager"],
       "Verdict (conforme / réserves / négatif / non vérifié), affirmations, contradictions, hypothèses, "
       "manques, corrections ; persistés dans la mission et l'audit."),
    _n("vfail", "F", 2350, 600, "Échec / expiration", "conclusions non vérifiées", "control",
       ["py:aiorg.manager.verification:VerificationEngine.run_round"],
       "Erreur, sortie invalide ou délai dépassé : la mission continue, mais le rapport le signale et la "
       "confiance est plafonnée."),
    # ---- B2. Synthèse ------------------------------------------------------------------------------
    _n("manager_synth", "B2", 2860, 200, "Manager · synthèse", "arbitrage + prise de position", "module",
       ["py:aiorg.manager.manager:Manager.synthesize", "py:aiorg.manager.manager:Manager.apply_verification_guard"],
       "Consolide, arbitre les contradictions, PREND POSITION sur chaque affirmation non vérifiée "
       "(retenue, corrigée, maintenue avec justification, incertaine) ; garde-fou déterministe ensuite."),
    _n("report", "B2", 2860, 470, "Rapport de mission", "Markdown audit", "module",
       ["py:aiorg.manager.report:render_report", "py:aiorg.manager.report:render_verification"],
       "Synthèse, contradictions, vérification indépendante (rendue depuis le rapport du vérificateur), "
       "recommandations, actions, incertitudes, coûts."),
    # ---- G. Sécurité -----------------------------------------------------------------------------------
    _n("permissions", "G", 3160, 120, "Permissions des agents", "jeu sûr par défaut", "control",
       ["py:aiorg.approval.permissions:sanitize_new_agent_permissions",
        "py:aiorg.registry.registry:AgentRegistry.set_permissions"],
       "Permissions élevées accordées par le propriétaire uniquement ; vérificateur : aucune possible."),
    _n("gate", "G", 3160, 290, "Passerelle d'approbation", "classement du risque", "control",
       ["py:aiorg.approval.policy:ApprovalGate.evaluate", "file:config/policy.yaml"],
       "Classe chaque action proposée : auto (sans effet externe), required (approbation humaine), "
       "deny (interdit / hors périmètre lab)."),
    _n("denied", "G", 3400, 120, "Refus", "interdit · hors périmètre", "control",
       ["py:aiorg.approval.service:ApprovalService.submit"],
       "Action refusée et non approuvable ; motifs dans le rapport."),
    _n("approvals", "G", 3160, 470, "Approbations", "code, expiration", "module",
       ["py:aiorg.approval.service:ApprovalService.approve", "py:aiorg.approval.service:ApprovalService.reject",
        "py:aiorg.approval.service:ApprovalService.expire_old"],
       "Seul un acteur owner approuve ; code exigé pour risque élevé ; expiration automatique."),
    _n("tg_approval", "G", 3400, 290, "Approbation Telegram", "bouton ✅ / ❌ + code", "service",
       ["py:aiorg.commands:approval_buttons", "py:aiorg.integrations.telegram.bot:TelegramBot._handle_callback"],
       "Demande envoyée au propriétaire ; décision par bouton ou /approve <id> <code>."),
    _n("executor", "G", 3400, 470, "Exécuteur", "dry-run (défaut) · n8n HMAC", "service",
       ["py:aiorg.approval.executor:DryRunExecutor", "py:aiorg.approval.executor:N8nWebhookExecutor"],
       "L'orchestrateur n'exécute jamais : action approuvée transmise signée HMAC à n8n, ou simulée."),
    # ---- H2. n8n exécution --------------------------------------------------------------------------------
    _n("n8n_exec", "H2", 3690, 290, "Exécuteur d'actions", "workflow n8n signé HMAC", "workflow",
       ["file:workflows/approval/aiorg-approved-action-executor.json"],
       "Vérifie la signature, aiguille vers un nœud configuré, renvoie un compte rendu signé."),
    _n("lab", "H2", 3690, 470, "Cibles du lab", "SSH lecture seule, API…", "external", [],
       "Aucune action réelle branchée à ce jour (exécution en dry-run).", impl="planned"),
    # ---- I. Supervision et persistance -----------------------------------------------------------------------
    _n("audit", "I", 560, 1230, "Audit chaîné", "SHA-256 · inaltérable", "store",
       ["py:aiorg.audit:AuditLog.record", "py:aiorg.audit:AuditLog.verify"],
       "Journal à chaînage de hachés (détection d'altération) + copie JSONL."),
    _n("logs", "I", 800, 1230, "Journaux", "conteneurs + JSONL", "store",
       ["file:infrastructure/docker/docker-compose.yml"],
       "Journaux Docker (rotation 10 Mo × 5) et data/logs/audit.jsonl."),
    _n("events", "I", 1040, 1230, "Bus d'événements", "pub/sub interne", "module",
       ["py:aiorg.events:EventBus.subscribe"],
       "Découple le cœur des notifications (Telegram) ; abonnés isolés."),
    _n("monitoring", "I", 1280, 1230, "Surveillance", "/health · status · diagnose", "script",
       ["file:scripts/status.ps1", "file:scripts/diagnose.ps1", "py:aiorg.cli:cmd_doctor"],
       "État des services, autotest, alertes Windows."),
    _n("backups", "I", 1630, 1230, "Sauvegardes", "pg_dump + n8n + .env DPAPI", "script",
       ["file:scripts/backup.ps1"],
       "Sauvegarde cohérente vérifiée (SHA-256), alertes en cas d'échec (ADR-014)."),
    _n("rotation", "I", 1870, 1230, "Rotation GFS", "7 / 4 / 6", "script",
       ["file:scripts/backup.ps1"], "Quotidiennes, hebdomadaires, mensuelles ; copie externe optionnelle."),
    _n("restore_test", "I", 2110, 1230, "Restauration de test", "environnement isolé", "script",
       ["file:scripts/verify-backup.ps1"],
       "Restauration hebdomadaire dans des conteneurs éphémères ; comptages comparés au manifeste."),
    _n("restore", "I", 2350, 1230, "Restauration production", "après sauvegarde pre-restore", "script",
       ["file:scripts/restore.ps1"], "Implémentée et testée dans le cloud ; non testée sur le HP.",
       impl="partial"),
    _n("tasks", "I", 2590, 1230, "Tâches planifiées", "\\AIORG\\Backup, Autostart…", "script",
       ["file:scripts/register-tasks.ps1"], "Planificateur Windows : sauvegardes, test de restauration, démarrage."),
    _n("docker", "I", 2830, 1230, "Pile Docker", "postgres · orchestrator · n8n", "service",
       ["file:infrastructure/docker/docker-compose.yml"],
       "Conteneurs restart unless-stopped, healthchecks, ports sur 127.0.0.1 uniquement."),
    _n("github", "I", 3070, 1230, "Synchronisation GitHub", "sync.ps1 · identité Amdjedd", "script",
       ["file:scripts/sync.ps1"], "Publication du code (jamais .env, config/local, data, sauvegardes)."),
]

# Modèles locaux affichés (état réel : installé ou non)
MODEL_NODES = [("qwen3:30b-a3b", "MoE · spécialistes, Manager, arbitre", 2090, 120),
               ("qwen3:8b", "rapide · secours", 2090, 260),
               ("nomic-embed-text", "embeddings 768 dim.", 2090, 400),
               ("gemma3:12b", "vérificateur (autre famille)", 2090, 540)]


def _e(src: str, dst: str, label: str = "", kind: str = "flow", events: list[str] | None = None,
       cond: str = "", bend: int = 0) -> dict[str, Any]:
    return {"id": f"{src}>{dst}", "source": src, "target": dst, "label": label, "kind": kind,
            "events": events or [], "cond": cond, "bend": bend}


EDGES: list[dict[str, Any]] = [
    # entrée
    _e("owner", "telegram_bot", "commande", events=["mission.created"]),
    _e("telegram_bot", "commands", "texte → commande", events=["mission.created"]),
    _e("rest_api", "commands", "POST /command, /missions", events=["mission.created"]),
    _e("claude_code", "mcp_server", "outils MCP"),
    _e("mcp_server", "commands", "missions, agents"),
    _e("wazuh", "n8n_wazuh", "alerte (webhook)"),
    _e("n8n_wazuh", "rest_api", "POST /missions local_only", events=["mission.created"]),
    _e("n8n_health", "rest_api", "GET /health", kind="data"),
    _e("n8n_briefing", "rest_api", "GET /status · POST /notify", kind="data"),
    # orchestration
    _e("commands", "manager_run", "lancer la mission", events=["mission.created", "mission.started"]),
    _e("commands", "factory", "/create, /activate", kind="control"),
    _e("commands", "killswitch", "/killswitch", kind="control"),
    _e("killswitch", "manager_run", "arrêt", kind="error", cond="si activé"),
    _e("limits", "manager_run", "borne", kind="control"),
    _e("manager_run", "manager_plan", "1 · planifier", events=["plan"]),
    _e("manager_plan", "registry", "spécialistes actifs", kind="data", events=["plan"]),
    _e("manager_plan", "router", "plan (profil manager)", kind="data", events=["llm:manager"], bend=-200),
    _e("factory", "registry", "nouvel agent (jeu sûr)", kind="control"),
    _e("manager_run", "consult", "2 · tâches", events=["task"]),
    # multi-agents (les arêtes vers les agents sont ajoutées dynamiquement)
    _e("consult", "questions", "3 · questions", cond="si un agent interroge un collègue", events=["question"]),
    _e("questions", "debate", "4 · débat", cond="mode debate, contestations ou écart de confiance > 0,4",
       events=["review"]),
    _e("debate", "verify_engine", "5 · positions finales", events=["verify"], bend=-470),
    _e("consult", "verify_engine", "réponses", events=["verify"], bend=-330),
    _e("bus", "postgres", "messages persistés", kind="data", events=["message"]),
    # IA
    _e("router", "ollama", "génération locale", events=["llm:ollama"]),
    _e("router", "claude", "si clé + budget", kind="flow", cond="ANTHROPIC_API_KEY et plafond", events=["llm:claude"]),
    _e("router", "errors", "échec / indisponible", kind="error"),
    _e("errors", "manager_run", "mission failed / repli", kind="error", bend=160),
    _e("memory", "embeddings", "vectoriser", kind="data"),
    _e("embeddings", "ollama", "/api/embed", kind="data", bend=-120),
    _e("memory", "postgres", "lecture / écriture", kind="data"),
    _e("postgres", "pgvector", "extension", kind="data"),
    _e("postgres", "history", "missions, rapports", kind="data"),
    # vérification
    _e("verify_engine", "verifier", "affirmations anonymisées", events=["verify"]),
    _e("memory", "verify_engine", "référentiel VALIDÉ", kind="data", bend=0),
    _e("verifier", "router", "profil verification", kind="data", events=["llm:verifier"], bend=-140),
    _e("verifier", "guards", "verdicts bruts", events=["verification"]),
    _e("guards", "corrections", "incorrectes / contestées", cond="si affirmations contestées", kind="loop",
       events=["correction_request"]),
    _e("corrections", "consult", "demande de correction à l'auteur", kind="loop", events=["correction_request"],
       bend=-560),
    _e("corrections", "verify_engine", "revérification (1 tour)", kind="loop", events=["verify"], bend=-60),
    _e("guards", "vreport", "verdict", events=["verification"]),
    _e("verify_engine", "vfail", "erreur / délai", kind="error", cond="échec ou expiration"),
    _e("vfail", "vreport", "non vérifié", kind="error"),
    _e("vreport", "manager_synth", "rapport OBLIGATOIRE", events=["synthesis"]),
    _e("manager_synth", "verify_engine", "contrôle de cohérence de la synthèse", kind="loop",
       events=["final_check"], bend=-250),
    # synthèse
    _e("manager_synth", "router", "synthèse (profil manager)", kind="data", events=["llm:manager"], bend=-520),
    _e("manager_synth", "consult", "seconde consultation", cond="information manquante décisive", kind="loop",
       events=["second"], bend=-640),
    _e("manager_synth", "report", "consolider", events=["report"]),
    _e("report", "memory", "mémoire collective (non validée)", kind="data", bend=260),
    _e("report", "notifications", "rapport", events=["report", "mission.completed"], bend=520),
    _e("notifications", "owner", "Telegram", events=["report", "mission.completed", "approval.requested"]),
    # sécurité
    _e("report", "gate", "8 · actions proposées", events=["action_proposal"]),
    _e("permissions", "gate", "droits de l'agent", kind="control"),
    _e("gate", "denied", "deny", kind="error", cond="interdit / hors lab", events=["approval.denied"]),
    _e("gate", "approvals", "required", cond="effet externe", events=["approval.requested"]),
    _e("gate", "executor", "auto", cond="sans effet externe", kind="flow", bend=60),
    _e("approvals", "tg_approval", "demande", events=["approval.requested"]),
    _e("tg_approval", "notifications", "boutons ✅ / ❌", events=["approval.requested"], bend=-700),
    _e("tg_approval", "approvals", "décision du propriétaire", kind="control", events=["approval.decided"],
       bend=60),
    _e("approvals", "executor", "approuvée", events=["approval.approved"]),
    _e("executor", "n8n_exec", "POST signé HMAC", cond="AIORG_EXECUTOR=n8n", events=["action.executed"]),
    _e("n8n_exec", "lab", "action", cond="nœud configuré"),
    _e("n8n_exec", "approvals", "compte rendu signé", kind="data", bend=140, events=["action.result"]),
    # supervision
    _e("manager_run", "audit", "événements audités", kind="data", events=["audit"], bend=200),
    _e("audit", "postgres", "chaîne", kind="data", bend=150),
    _e("events", "notifications", "abonnés", kind="data", bend=-200),
    _e("postgres", "backups", "pg_dump -Fc", kind="data"),
    _e("tasks", "backups", "planifie", kind="control", bend=120),
    _e("backups", "rotation", "rotation", kind="data"),
    _e("rotation", "restore_test", "archive la plus récente", kind="data"),
    _e("restore_test", "restore", "même procédure", kind="data"),
    _e("backups", "notifications", "alerte si échec", kind="error", bend=360),
    _e("monitoring", "docker", "sondes", kind="data", bend=120),
    _e("monitoring", "rest_api", "GET /health", kind="data", bend=-120),
    _e("audit", "logs", "copie JSONL", kind="data"),
    _e("docker", "logs", "journaux conteneurs", kind="data", bend=110),
    _e("docker", "postgres", "conteneur postgres (volume aiorg_pgdata)", kind="data", bend=-90),
    _e("tasks", "docker", "Autostart : démarre la pile", kind="control"),
    _e("github", "docker", "update.ps1 : mise à jour + reconstruction", kind="control", bend=90),
    _e("resume", "manager_run", "reprise (non implémentée)", kind="control"),
]


# --------------------------------------------------------------------------
# Observation des appels API (preuve réelle d'activité n8n / scripts)
# --------------------------------------------------------------------------
class ApiObserver:
    """Dernier appel observé par (chemin, source). Source « n8n » si l'IP cliente est
    celle du conteneur n8n (résolution DNS du réseau Docker), sinon « hôte »."""

    def __init__(self, n8n_host: str = "n8n"):
        self.n8n_host = n8n_host
        self._seen: dict[tuple[str, str], dict[str, Any]] = {}
        self._n8n_ip: tuple[float, str | None] = (0.0, None)
        self._lock = threading.Lock()

    def _n8n_address(self) -> str | None:
        ts, ip = self._n8n_ip
        if time.monotonic() - ts < 300:
            return ip
        try:
            ip = socket.gethostbyname(self.n8n_host)
        except OSError:
            ip = None
        self._n8n_ip = (time.monotonic(), ip)
        return ip

    def record(self, path: str, client_ip: str | None) -> None:
        if path.startswith("/ui"):
            return
        group = "/" + path.strip("/").split("/")[0] if path.strip("/") else "/"
        source = "n8n" if client_ip and client_ip == self._n8n_address() else "hôte"
        with self._lock:
            item = self._seen.setdefault((group, source), {"count": 0})
            item["count"] += 1
            item["last"] = time.time()

    def last(self, group: str, source: str) -> dict[str, Any] | None:
        with self._lock:
            v = self._seen.get((group, source))
            return dict(v) if v else None


def _ago(ts: float | None) -> str:
    if not ts:
        return "jamais"
    s = int(time.time() - ts)
    return f"il y a {s} s" if s < 120 else f"il y a {s // 60} min" if s < 7200 else f"il y a {s // 3600} h"


# --------------------------------------------------------------------------
# Statut en direct
# --------------------------------------------------------------------------
class TopologyService:
    def __init__(self, c: Any, app_state: Any = None, observer: ApiObserver | None = None,
                 cache_s: float = 10.0):
        self.c = c
        self.app_state = app_state
        self.observer = observer or ApiObserver()
        self.cache_s = cache_s
        self._cache: tuple[float, dict[str, Any] | None] = (0.0, None)
        self._audit_cache: tuple[float, tuple[bool, int | None]] = (0.0, (True, None))
        self._lock = threading.Lock()

    # -- sondes ---------------------------------------------------------------
    def _http_ok(self, url: str) -> tuple[bool, str]:
        try:
            import httpx2 as httpx

            r = httpx.get(url, timeout=1.5)
            return r.status_code == 200, f"HTTP {r.status_code}"
        except Exception as exc:  # noqa: BLE001
            return False, truncate(type(exc).__name__ + ": " + str(exc), 120)

    def _audit_ok(self) -> tuple[bool, int | None]:
        ts, val = self._audit_cache
        if time.monotonic() - ts > 60:
            val = self.c.audit.verify()
            self._audit_cache = (time.monotonic(), val)
        return val

    def statuses(self) -> dict[str, dict[str, Any]]:
        c = self.c
        st: dict[str, dict[str, Any]] = {}

        def put(nid: str, status: str, detail: str, **metrics: Any) -> None:
            st[nid] = {"status": status, "detail": detail, "metrics": metrics}

        db_ok = c.db.ping()
        killed = bool(c.db.get_state("killswitch", False))
        put("postgres", "active" if db_ok else "error",
            ("PostgreSQL" if c.db.is_postgres else "SQLite (test)") + (" joignable" if db_ok else " injoignable"))
        if c.db.is_postgres and db_ok:
            try:
                from sqlalchemy import text

                with c.db.connect() as conn:
                    ver = conn.execute(text("SELECT extversion FROM pg_extension WHERE extname='vector'")).scalar()
                put("pgvector", "active" if ver else "error", f"extension vector {ver or 'absente'}")
            except Exception as exc:  # noqa: BLE001
                put("pgvector", "error", truncate(str(exc), 120))
        else:
            put("pgvector", "inactive", "base SQLite : recherche vectorielle calculée en Python")
        mstats = {}
        try:
            mstats = c.memory.stats()
        except Exception:  # noqa: BLE001
            pass
        put("memory", "active" if db_ok else "error", "mémoires : " + (", ".join(f"{k} {v}" for k, v in mstats.items())
                                                                     or "aucune"), **mstats)
        missions_list = c.manager.list_missions(200)
        running = [m for m in missions_list if m["status"] in ("pending", "running")]
        put("history", "active" if db_ok else "error", f"{len(missions_list)} mission(s) récentes, "
            f"{len(running)} en cours")
        put("manager_run", "error" if killed else "active",
            "ARRÊT D'URGENCE ACTIF" if killed else f"{len(running)} mission(s) en cours", running=len(running))
        put("killswitch", "error" if killed else "inactive", "actif : missions bloquées" if killed else "inactif")
        for nid in ("manager_plan", "manager_synth", "report", "consult", "questions", "debate", "bus",
                    "commands", "limits", "factory", "guards", "corrections", "vreport", "events", "errors",
                    "permissions", "gate", "denied"):
            put(nid, "error" if killed and nid in ("consult", "manager_plan") else "active", "module chargé")
        put("resume", "planned", "non implémentée")
        lim = c.manager.limits
        st["limits"]["detail"] = (f"{lim.max_llm_calls} appels, {lim.max_seconds} s, {lim.max_rounds} tours, "
                                  f"{lim.max_cost_usd:.2f} USD / mission ; dépensé aujourd'hui "
                                  f"{c.spend_guard.spent_today():.4f} USD")
        # agents
        specs = c.registry.list()
        enabled = [s for s in specs if s.enabled]
        put("registry", "active" if db_ok else "error", f"{len(enabled)} actif(s) / {len(specs)} agent(s)")
        # vérification
        eng = c.consultation.verification
        vspec = c.registry.get(eng.verifier_id)
        if not eng.enabled:
            vstat, vdet = "inactive", "désactivée (config/limits.yaml)"
        elif not vspec or not vspec.enabled:
            vstat, vdet = "error", "agent vérificateur absent"
        else:
            vstat, vdet = "active", (f"profil {vspec.model_profile}, permissions {vspec.permissions}, "
                                     f"délai {eng.timeout_s:.0f} s, diversité {eng.model_diversity}")
        put("verifier", vstat, vdet)
        put("verify_engine", vstat, f"modes {sorted(eng.modes)}, ≤ {eng.max_claims} affirmations, "
                                    f"anonymisation {'oui' if eng.anonymize else 'non'}")
        put("vfail", "active" if vstat == "active" else "inactive", f"délai {eng.timeout_s:.0f} s")
        # IA
        providers = c.router.providers
        ollama = providers.get("ollama")
        installed: set[str] = set()
        if ollama is not None:
            try:
                installed = set(ollama.list_models())
            except Exception:  # noqa: BLE001
                installed = set()
            put("ollama", "active" if installed else "error",
                f"{len(installed)} modèle(s) installé(s)" if installed else "injoignable ou aucun modèle",
                models=sorted(installed))
        elif "mock" in providers:
            put("ollama", "inactive", "mode simulé (AIORG_LLM_MODE=mock) : fournisseur déterministe de test")
        else:
            put("ollama", "inactive", "désactivé (config/models.yaml)")
        claude = providers.get("claude")
        if claude is not None and claude.available():
            put("claude", "active", "clé configurée ; plafond journalier "
                f"{c.settings.daily_budget_usd:.2f} USD")
        else:
            put("claude", "inactive", "non configuré (ANTHROPIC_API_KEY vide, choix du propriétaire)")
        circuits = c.router.status()
        open_c = [k for k, v in circuits.items() if v.get("circuit_open")]
        put("router", "error" if open_c else "active",
            ("circuit ouvert : " + ", ".join(open_c)) if open_c else
            "profils : " + ", ".join(sorted(c.models_cfg.get("profiles", {}))))
        st["errors"] = {"status": "error" if open_c else "active",
                        "detail": ("circuit ouvert : " + ", ".join(open_c)) if open_c else "aucun circuit ouvert",
                        "metrics": {}}
        emb = c.memory.embedder
        put("embeddings", "active", f"{emb.model_name}")
        for name, _, _, _ in MODEL_NODES:
            nid = "model:" + name
            if "mock" in providers:
                put(nid, "inactive", "mode simulé : modèle non sollicité")
            else:
                ok = name in installed or f"{name}:latest" in installed
                put(nid, "active" if ok else "inactive", "installé" if ok else "non installé")
        # entrée
        bot = getattr(self.app_state, "telegram_bot", None) if self.app_state is not None else None
        polling = any(t.name == "telegram-poll" and t.is_alive() for t in threading.enumerate())
        if bot is None:
            put("telegram_bot", "inactive", "désactivé (jeton ou liste blanche absents)")
        else:
            put("telegram_bot", "active" if (polling or c.settings.telegram_mode == "webhook") else "error",
                f"mode {c.settings.telegram_mode}" + ("" if polling or c.settings.telegram_mode == "webhook"
                                                      else " : boucle de polling arrêtée"))
        put("notifications", st["telegram_bot"]["status"], "via le bot Telegram")
        put("owner", "active", f"{len(c.settings.telegram_allowed_user_ids)} identifiant(s) autorisé(s)")
        put("rest_api", "active", "en service (cette console l'utilise)")
        put("mcp_server", "inactive", "lancé à la demande (docker exec -i) ; non testé sur le HP")
        put("claude_code", "inactive", "non configuré")
        # sécurité
        pend = c.approvals.list("pending")
        put("approvals", "active", f"{len(pend)} approbation(s) en attente", pending=len(pend))
        put("tg_approval", st["telegram_bot"]["status"], f"{len(pend)} demande(s) en attente")
        put("executor", "active", "dry-run (simulation, aucune action réelle)" if c.settings.executor != "n8n"
            else "n8n (HMAC)")
        # n8n
        n8n_url = os.environ.get("AIORG_N8N_HEALTH_URL", "http://n8n:5678/healthz")
        probed = c.db.is_postgres  # hors pile Docker (tests) : n8n n'est pas sondé => « inconnu »
        ok, why = self._http_ok(n8n_url) if probed else (False, "non sondé (hors pile Docker)")
        down = "error" if probed else "unknown"
        put("n8n_exec", "active" if ok and c.settings.executor == "n8n" else "inactive" if ok else down,
            ("n8n joignable ; " if ok else f"n8n : {why} ; ") +
            ("exécution réelle" if c.settings.executor == "n8n" else "exécuteur en dry-run : workflow non sollicité"))
        h = self.observer.last("/health", "n8n")
        put("n8n_health", "active" if h and time.time() - h["last"] < 1800 else ("unknown" if ok else down),
            f"dernière sonde /health par n8n : {_ago(h['last'] if h else None)}"
            + ("" if ok else f" ; n8n : {why}"))
        b = self.observer.last("/notify", "n8n")
        s_ = self.observer.last("/status", "n8n")
        last_b = max([x["last"] for x in (b, s_) if x] or [0])
        put("n8n_briefing", "active" if last_b else ("unknown" if ok else down),
            f"dernier appel /status ou /notify par n8n : {_ago(last_b or None)} (depuis le démarrage)")
        w = self.observer.last("/missions", "n8n")
        put("n8n_wazuh", "active" if w else ("unknown" if ok else down),
            f"dernière mission créée par n8n : {_ago(w['last'] if w else None)} (depuis le démarrage)")
        put("wazuh", "unknown", "intégration Wazuh → n8n non configurée côté lab")
        put("lab", "planned", "aucune action réelle branchée (dry-run)")
        # supervision
        intact, bad = self._audit_ok()
        put("audit", "active" if intact else "error", "chaîne intègre" if intact else f"ALTÉRATION à l'entrée {bad}")
        put("logs", "active", "rotation json-file 10 Mo × 5")
        for key, nid in (("backup", "backups"), ("restore_test", "restore_test")):
            hb = c.db.get_state(f"heartbeat.{key}")
            if not hb:
                put(nid, "unknown", "aucun signal reçu des scripts depuis la mise à jour")
            else:
                put(nid, "active" if hb.get("ok") else "error",
                    f"{'OK' if hb.get('ok') else 'ÉCHEC'} · {hb.get('at', '?')} · {truncate(hb.get('detail', ''), 160)}")
        put("rotation", st["backups"]["status"], "GFS 7 / 4 / 6 (backup.ps1)")
        put("restore", "inactive", "manuelle ; non testée sur le HP (destructive)")
        # Le Planificateur Windows n'est pas observable depuis le conteneur : jamais présenté comme actif
        put("tasks", "unknown", "non observable depuis l'orchestrateur (Planificateur Windows) : "
            "voir scripts\\status.ps1")
        put("monitoring", "active", "/health en service")
        put("docker", "active" if c.db.is_postgres else "inactive",
            "conteneur orchestrateur en service" if c.db.is_postgres else "hors Docker (test)")
        put("github", "unknown", "publication manuelle (scripts\\sync.ps1)")
        put("events", "active", "abonnés : " + str(sum(len(v) for v in c.events._subs.values())))
        return st

    # -- topologie complète -------------------------------------------------------
    def topology(self, force: bool = False) -> dict[str, Any]:
        with self._lock:
            ts, cached = self._cache
            if cached and not force and time.monotonic() - ts < self.cache_s:
                return cached
        st = self.statuses()
        nodes = [dict(n) for n in NODES]
        for name, sub, x, y in MODEL_NODES:
            nodes.append(_n("model:" + name, "D", x, y, name, sub, "model", [],
                            "Modèle local Ollama (état réel : `ollama list`)."))
        edges = [dict(e) for e in EDGES]
        edges += [_e("ollama", "model:" + name, "", kind="data", events=["llm:" + name])
                  for name, *_ in MODEL_NODES if name != "nomic-embed-text"]
        edges.append(_e("embeddings", "model:nomic-embed-text", "", kind="data"))
        # agents dynamiques (registre réel), dans la zone C
        specs = [s for s in self.c.registry.list() if s.id not in ("manager", "verifier")]
        y = 120
        for s in specs:
            nid = "agent:" + s.id
            nodes.append(_n(nid, "C", 1330, y, s.name, f"{s.id} · {s.model_profile}", "agent",
                            ["py:aiorg.agents.runtime:SpecialistAgent.respond"],
                            f"{s.role or s.department}. Compétences : {', '.join(s.skills[:6])}."))
            st[nid] = {"status": "active" if s.enabled else "inactive",
                       "detail": ("actif" if s.enabled else "désactivé") + f" · permissions : {', '.join(s.permissions)}",
                       "metrics": {"builtin": s.builtin, "version": s.version}}
            edges.append(_e("consult", nid, "", kind="flow", events=["task:" + s.id]))
            edges.append(_e(nid, "router", "", kind="data", events=["llm:" + s.id]))
            edges.append(_e(nid, "bus", "", kind="data"))
            y += 105
            if y > 960:
                break
        for n in nodes:
            n.update(st.get(n["id"], {"status": "unknown", "detail": "état non observable", "metrics": {}}))
            if n["impl"] == "planned":
                n["status"] = "planned"
        known = {n["id"] for n in nodes}
        edges = [e for e in edges if e["source"] in known and e["target"] in known]
        out = {"zones": ZONES, "nodes": nodes, "edges": edges, "generated_at": time.time(),
               "llm_mode": self.c.settings.llm_mode}
        with self._lock:
            self._cache = (time.monotonic(), out)
        return out
