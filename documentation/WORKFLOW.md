# Grand workflow global — console de supervision

> Décision : ADR-019 · Code : `orchestrator/aiorg/ui/` (`topology.py`, `trace.py`, `routes.py`,
> `static/`) · Tests : `orchestrator/tests/test_ui_workflow.py`.

## 1. Accès

```powershell
.\scripts\ui.ps1 -CopyToken
```

Ouvre `http://127.0.0.1:8800/ui` (orchestrateur, local uniquement) et copie le jeton
`AIORG_API_TOKEN` dans le presse-papiers sans l'afficher. La page demande ce jeton ; il reste dans
l'onglet (`sessionStorage`) et n'est envoyé qu'à l'orchestrateur local. « Déconnexion » l'efface.

## 2. Une seule vue globale, de gauche à droite

| Zone | Contenu (composants réels) |
|---|---|
| **A** Entrée & communication | propriétaire, bot Telegram, API REST, serveur MCP, notifications |
| **H** n8n — déclencheurs | alerte Wazuh → mission, surveillance des services, briefing quotidien |
| **B** Orchestration | CommandService, Manager (plan, cycle de mission), limites, arrêt d'urgence, fabrique, reprise (non implémentée) |
| **C** Système multi-agents | registre, consultation, questions, débat, bus de messages, **agents réels du registre** |
| **D** Intelligence artificielle | routeur, Ollama, `qwen3:30b-a3b`, `qwen3:8b`, `nomic-embed-text`, Claude, erreurs & repli |
| **E** Mémoire | mémoire partagée, embeddings, PostgreSQL, pgvector, historique |
| **F** Vérification indépendante | `ConsultationEngine.verify`, vérificateur, garde-fous, corrections & revérification, rapport, échec/expiration |
| **B** Synthèse & rapport | synthèse du Manager (prise de position), rapport de mission |
| **G** Sécurité | permissions, passerelle d'approbation, refus, approbations, approbation Telegram, exécuteur |
| **H** n8n — exécution | exécuteur d'actions signé HMAC, cibles du lab (non branchées) |
| **I** Supervision & persistance | audit chaîné, journaux, bus d'événements, surveillance, sauvegardes, rotation GFS, restauration de test, restauration production, tâches planifiées, pile Docker, GitHub |

Les sous-processus (étapes du cycle de mission, du routeur, de la vérification, du bot) sont
détaillés dans le **panneau latéral** au clic, sans remplacer la vue globale.

## 3. Fidélité au système réel

- Chaque bloc référence du **code réel** (`module:Objet.méthode`) ou un **fichier du dépôt**
  (workflow n8n, script PowerShell, configuration). Le test
  `test_every_component_maps_to_real_code_or_file` importe chaque référence : un bloc qui ne
  correspond plus au code fait échouer la suite.
- Le graphe est **connexe** (un seul workflow, aucun bloc isolé) : `test_graph_is_one_connected_global_workflow`.
- Les agents affichés sont ceux du registre (actifs / désactivés) ; le Manager et le vérificateur
  ont leurs blocs propres.
- Statut d'implémentation : « NON IMPLÉMENTÉ » (violet, pointillés) pour la reprise après
  redémarrage et les actions réelles du lab ; « NON VALIDÉ HP » pour MCP, Claude, Wazuh, la
  restauration en production.

## 4. États (sondes réelles, actualisées toutes les 15 s)

| État | Couleur | Exemples de preuve |
|---|---|---|
| actif | vert | base joignable, extension `vector` présente, modèle dans `ollama list`, boucle Telegram vivante |
| inactif | gris | Claude sans clé, exécuteur en dry-run, agent désactivé, mode simulé |
| erreur | rouge | base injoignable, circuit ouvert, arrêt d'urgence, chaîne d'audit altérée, sauvegarde en échec |
| inconnu | orange | rien d'observé : jamais présenté comme actif (ex. n8n tant qu'aucun appel n'a été vu, sauvegardes avant le premier signal) |
| non implémenté | violet | fonctionnalité prévue |

Sources : `Database.ping`, `pg_extension`, `/api/tags` d'Ollama, `ClaudeProvider.available`,
fils d'exécution (`telegram-poll`), `GET http://n8n:5678/healthz`, appels API observés depuis
l'adresse du conteneur n8n (`/health`, `/status`, `/notify`, `/missions`), `ApprovalService`,
`AuditLog.verify` (60 s de cache), signaux des scripts (`POST /supervision/heartbeat` envoyé par
`backup.ps1` et `verify-backup.ps1 -RestoreTest`).

## 5. Suivi des exécutions (événements réels)

Sélection d'une mission (ou « Direct » : la plus récente). La trace est **relue depuis la base**,
jamais simulée :

| Source | Événements | Blocs / connexions animés |
|---|---|---|
| table `missions` | `mission.created` | Telegram ou API → CommandService → Manager |
| messages `decision` | `plan`, `verification.decision`, `verification.disposition` | Manager → plan → registre ; garde-fous → corrections ; rapport de vérification → synthèse |
| messages `task` / `response` | quel agent reçoit une mission, réponses | consultation ↔ agent |
| messages `question` / `answer` / `challenge` | dialogue entre agents | liens dynamiques agent → agent (sarcelle, rouge) |
| messages `review` | tours de débat | questions → débat |
| messages `verify` / `verification` | début et rapport du vérificateur (compteurs, échec) | moteur → vérificateur → garde-fous → rapport (ou → échec) |
| message `verify` (`final_check`) | `final_check` : contrôle de cohérence de la synthèse | synthèse → moteur de vérification → vérificateur |
| messages `verify` / `verification` (arbitrage) | `arbitration`, `arbitration.result` : objections confirmées / rejetées | vérificateur → garde-fous (rouge si une objection est rejetée) |
| messages `correction_request` / `correction` | correction demandée, réponse de l'auteur | corrections → consultation → agent |
| table `usage` | **quel agent a appelé quel modèle** (tokens, coût) | agent → routeur → Ollama → modèle |
| messages `action_proposal` | verdict de la passerelle | rapport → passerelle → refus / approbations / exécuteur |
| table `approvals` | approbation demandée / décidée | approbations ↔ approbation Telegram → exécuteur |
| messages `report`, audit | rapport, fin, échec, arrêt, vérification terminée | synthèse → rapport → notifications → propriétaire |

Lecture : blocs et liens **parcourus** (contour violet), **3 derniers événements** (halo et flux
animé), chronologie en bas (clic = positionner le curseur), lecture pas à pas ou rejouée (▶),
mode Direct (rafraîchi toutes les 3 s pendant une mission).

## 6. Sécurité de la page

- Aucune dépendance externe (pas de CDN) : moteur SVG maison, fonctionne hors ligne.
- CSP stricte (`script-src 'self'`, `style-src 'self'`, `frame-ancestors 'none'`), `nosniff`,
  `no-referrer`, `no-store`.
- Données des modèles affichées uniquement en texte (`textContent`), jamais interprétées en HTML.
- Toutes les données exigent le jeton Bearer ; la page elle-même ne contient aucune donnée.
- Lecture seule : la console n'approuve rien et ne lance aucune mission.

## 7. Limites actuelles

- État d'activation des workflows n8n non lisible (API n8n non configurée) : l'activité est
  déduite des appels réellement reçus depuis le conteneur n8n depuis le dernier démarrage de
  l'orchestrateur.
- Sauvegardes : état connu seulement après le premier signal d'un script mis à jour.
- Rafraîchissement par interrogation (3 à 15 s), pas de flux temps réel (SSE/WebSocket).
- Trace d'une seconde consultation et des actions : affichée, mais sans détail des nœuds n8n.
