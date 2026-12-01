# Architecture technique

## 1. Vue d'ensemble

```
                         ┌──────────────────────────── PC HP Windows 11 ────────────────────────────┐
  iPhone                 │                                                                           │
 ┌────────┐  HTTPS       │  Docker Desktop (WSL2)                                                    │
 │Telegram│◄────────────►│ ┌───────────────────────── réseau aiorg ──────────────────────────────┐   │
 └────────┘ (long polling│ │                                                                      │   │
            sortant)     │ │  ┌──────────────── orchestrator (Python) ─────────────────┐          │   │
                         │ │  │ Telegram bot ─┐                                         │          │   │
                         │ │  │ API REST ─────┼─► CommandService ─► Manager             │          │   │
                         │ │  │ MCP (stdio) ──┘        │              │ plan/synthèse    │          │   │
                         │ │  │                        ▼              ▼                  │          │   │
                         │ │  │   Registre agents   ConsultationEngine ─► Spécialistes   │          │   │
                         │ │  │   Fabrique          (questions, débats)    (runtime)     │          │   │
                         │ │  │        │                 │ MessageBus        │           │          │   │
                         │ │  │        ▼                 ▼                   ▼           │          │   │
                         │ │  │   ApprovalGate ◄── actions proposées    ModelRouter ─────┼──┐       │   │
                         │ │  │   ApprovalService ─► exécuteur (dry-run | n8n HMAC)      │  │       │   │
                         │ │  │   AuditLog (SHA-256 chaîné) · SpendGuard · Killswitch    │  │       │   │
                         │ │  └────────┬───────────────────────────────┬────────────────┘  │       │   │
                         │ │           │ SQL                           │ webhook signé      │       │   │
                         │ │  ┌────────▼─────────┐            ┌────────▼────────┐          │       │   │
                         │ │  │ PostgreSQL 17    │◄───────────│ n8n 2.49.8      │          │       │   │
                         │ │  │ + pgvector 0.8.7 │  base n8n  │ automatisations │          │       │   │
                         │ │  └──────────────────┘            └─────────────────┘          │       │   │
                         │ └──────────────────────────────────────────────────────────────┘ │       │   │
                         │                                                                   │       │   │
                         │  Ollama natif (127.0.0.1:11434) ◄── host.docker.internal ─────────┘       │   │
                         └───────────────────────────────────────────────────────────────────────────┘
                                                     │ HTTPS (si clé configurée)
                                                     ▼
                                              API Anthropic (Claude)
```

Répartition des responsabilités (réponse à la question « n8n ou orchestrateur ? ») :

| Composant | Rôle | Ne fait pas |
|---|---|---|
| **Orchestrateur aiorg** | agents, conversations, débats, mémoire, budgets, permissions, approbations, audit | intégrations SaaS diverses, planification cron |
| **n8n** | déclencheurs (cron, webhooks Wazuh), intégrations (OPNsense, Wazuh API, SSH lab), exécution des actions **approuvées** | décider, raisonner, approuver |
| **PostgreSQL + pgvector** | état, messages, mémoire vectorielle, audit, usage ; base n8n séparée | — |
| **Ollama** | inférence locale (défaut), embeddings | — |
| **Claude** | planification/synthèse/arbitrage complexes, escalade | traiter les missions `local_only` |

## 2. Cycle d'une mission

```
Demande (Telegram/API/MCP/n8n)
  └─► CommandService.parse()  — commande slash ou intention FR
        └─► Manager.create_mission() — refus si arrêt d'urgence
              └─► run_mission (thread)
                   0. environnement    VM du lab requises sondées (réponse applicative) ; relevé réel en
                                       lecture seule (Wazuh, OPNsense) des VM joignables — documentation/LAB.md
                   1. plan()           explicite > LLM (profil manager) > heuristique (alias/compétences)
                   2. consult()        TASK → spécialistes en parallèle (max 2 appels simultanés)
                   3. resolve_questions()  QUESTION → ANSWER → CORRECTION (profondeur 1)
                   4. debate()         si mode debate, contestations, ou écart de confiance > 0,4
                                       REVIEW + CHALLENGE par tour, arrêt si aucune contestation
                   5. verify_and_correct()  VÉRIFICATION INDÉPENDANTE (agent `verifier`, contexte isolé,
                                       auteurs anonymisés) VERIFY → VERIFICATION ; CORRECTION_REQUEST →
                                       CORRECTION ; revérification (1 tour) — documentation/VERIFICATION.md
                   6. synthesize()     rapport de vérification OBLIGATOIRE + prise de position + arbitrage
                                       (repli déterministe sans modèle) ; apply_verification_guard()
                   7. seconde consultation ciblée (au plus une) → re-synthèse
                   8. submit_actions() ApprovalGate : auto | required (Telegram ✅/❌) | deny
                   9. rapport Markdown → mémoire collective (non validée) → notification
```

Toute limite atteinte (`BudgetExceeded`) clôt la mission en **rapport partiel**
(statut `partial`) ; un arrêt (`/stop`, `/killswitch`) lève `MissionStopped`
avant le prochain message ou appel modèle.

## 3. Protocole de communication

Enveloppe persistée (table `messages`) : `id` ordonné dans le temps,
`mission_id`, `thread_id`, `round`, `sender`, `recipient`, `type`, `content`,
`payload` (sortie structurée), `in_reply_to`, `model`, `tokens_in/out`, `cost_usd`.

Types : `task`, `response`, `question`, `answer`, `challenge`, `review`,
`verify`, `verification`, `correction_request`, `correction`, `decision`, `report`,
`action_proposal`, `system`. Détails : [documentation/PROTOCOL.md](documentation/PROTOCOL.md).

Chaque spécialiste répond par un objet JSON validé (`AgentResponse`) :
`position`, `analysis`, `confidence`, `findings`, `questions[{to, question}]`,
`challenges[{target, point, severity}]`, `agreements`, `actions[...]`,
`references`. Les sorties sont contraintes par JSON Schema côté Claude
(`output_config.format`) et côté Ollama (`format`), puis réparées/validées
(tolérance aux blocs `<think>`, balises Markdown, JSON partiel).

## 4. Mémoire

| Niveau | Contenu | Écriture | Lecture |
|---|---|---|---|
| Individuelle (`scope=individual`, `agent_id`) | analyses, missions, décisions de l'agent | automatique après chaque réponse (sans appel IA) | k=3 plus pertinents |
| Collective (`scope=collective`) | rapports de mission, procédures, documentation, résultats validés | rapport auto (non validé) ; `/validate` (propriétaire) ; action `memory.write.collective` approuvée | k=3, résultats **validés** en priorité |

Recherche : embeddings `nomic-embed-text` (768 dim.) via Ollama, index HNSW
cosinus pgvector ; repli lexical déterministe (hashing) si le modèle
d'embedding est absent. Le prompt reçoit au plus ~3 000 caractères de mémoire
et ~4 000 de fil de discussion : **jamais l'historique complet**.

## 5. Routage des modèles

`config/models.yaml` définit des profils (`local-fast`, `local-code`,
`analysis`, `reasoning`, `manager`), chacun étant une **chaîne de secours**
ordonnée. Le routeur prend le premier candidat qui satisfait :
fournisseur disponible · circuit non ouvert · modèle Ollama **déjà installé** ·
coût estimé ≤ budget mission et plafond journalier · mission non `local_only`
pour un modèle cloud. Escalade : complexité estimée `high` (heuristique
gratuite) ⇒ profil `reasoning` si l'agent l'autorise.

Claude : SDK officiel `anthropic`, modèle par défaut `claude-opus-5-5`, pensée
adaptative (paramètre omis), `output_config.effort` par profil, sorties
structurées, repli serveur en cas de refus (`fallbacks: "default"`, beta
`server-side-fallback-2026-07-01`) puis repli local. Détails et étude
matérielle : [documentation/MODELS.md](documentation/MODELS.md).

## 6. Approbation et permissions

- **Permissions** (par agent) : jeu sûr par défaut (`memory.*`, `agents.consult`,
  `actions.propose`, `scripts.draft`). Permissions élevées (`exec.lab`,
  `offensive.lab`, `network.external`, `comms.external`, `deploy`, `spend`)
  : **octroi propriétaire uniquement** (`/grant … confirmer`), jamais à la création.
- **Politique** (`config/policy.yaml`) par type d'action : `auto` / `required` / `deny`,
  risque `low…critical`, permission requise, `lab_only` pour l'offensif.
- **Contrôles additionnels** : motifs destructeurs ⇒ `critical` ; outil offensif dans
  une commande ⇒ requalification `offensive.test` ; cible hors `lab_scope` ⇒ refus
  non approuvable ; arrêt d'urgence ⇒ refus.
- **Décision** : propriétaire uniquement ; code de confirmation pour `high`/`critical` ;
  expiration (60 min) ; revérification statut + arrêt d'urgence juste avant exécution.
- **Exécution** : l'orchestrateur n'exécute jamais de commande système.
  `dryrun` (défaut) journalise ; `n8n` transmet un message signé HMAC-SHA256
  (anti-rejeu 300 s) au workflow exécuteur, qui renvoie un compte rendu signé.

## 7. Modèle de données (PostgreSQL)

`agents`, `missions`, `messages`, `memories` (vector(768) + HNSW), `approvals`,
`usage`, `audit_log` (chaîne de hachés), `system_state` (arrêt d'urgence).
Schéma créé au démarrage (SQLAlchemy Core) ; rôles et bases séparés pour
l'orchestrateur et n8n (`infrastructure/database/init/01-init.sh`).

## 8. Interfaces

- **Telegram** : long polling sortant (aucun port entrant) ; mode webhook HTTPS
  optionnel (Cloudflare Tunnel, secret `X-Telegram-Bot-Api-Secret-Token`).
- **API REST** (`127.0.0.1:8800`, Bearer) : missions, agents, approbations,
  arrêt d'urgence, usage, audit, `/notify`, `/command`, `/lab`, `/lab/observations/{vm}`, `/approvals/{id}/retry`.
- **Cycle d'approbation** (v0.4.0) : décision → exécution idempotente → statut de mission dérivé
  et réconcilié par le Manager (y compris au redémarrage) ; empreinte de l'action présentée ;
  disponibilité des VM du lab vérifiée avant exécution — [documentation/APPROVALS.md](documentation/APPROVALS.md).
- **Laboratoire** (v0.5.0) : sondes applicatives de disponibilité et relevés réels **en lecture seule**
  (Wazuh, OPNsense) transmis aux spécialistes et au vérificateur des missions dépendantes ;
  `/observe`, `GET /lab/observations/{vm}` — [documentation/LAB.md](documentation/LAB.md).
- **MCP** (stdio) : `python -m aiorg mcp` — état, agents, missions ; **sans** outil
  d'approbation.
- **CLI** : `python -m aiorg …`.
- **Console de supervision** (`127.0.0.1:8800/ui`, Bearer) : grand workflow global interactif,
  statuts réels, trace d'exécution des missions — [documentation/WORKFLOW.md](documentation/WORKFLOW.md).

## 9. Choix et comparaison des technologies

Voir [DECISIONS.md](DECISIONS.md) pour la justification complète (ADR-001 à ADR-012).
