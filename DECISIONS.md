# Décisions techniques (ADR)

Format : contexte → décision → justification → conséquences. Statut entre crochets.

## ADR-001 — Orchestrateur dédié + n8n pour les automatisations [acceptée]
**Contexte.** Agents conversant entre eux, débats bornés, budgets, permissions et approbations sont le cœur du projet.
**Décision.** Un orchestrateur Python dédié (`aiorg`) gère agents et conversations ; n8n gère déclencheurs, intégrations et exécution des actions approuvées.
**Justification.** n8n excelle en intégration (300+ nœuds, cron, webhooks) mais ses nœuds « AI Agent » ne fournissent pas nativement : contestations inter-agents typées, arrêt à convergence, budgets par mission (tokens/coût/durée), permissions par agent, audit chaîné. Encoder cela dans des workflows JSON serait fragile et peu testable.
**Conséquences.** Deux composants à exploiter, mais frontière nette : n8n ne décide ni n'approuve ; l'orchestrateur n'exécute jamais de commande système.

## ADR-002 — Pas de framework multi-agents en v1 (LangGraph / CrewAI / AutoGen) [acceptée, à réévaluer]
**Comparaison.**

| Critère | LangGraph | CrewAI | AutoGen | Noyau maison |
|---|---|---|---|---|
| Graphe d'états, reprise | ✅ checkpoints, interruptions humaines | partiel | partiel | missions persistées, pas de reprise mi-parcours |
| Contrôle fin budgets/permissions | à construire | abstractions opaques | à construire | natif (chaque appel passe par le routeur) |
| Dépendances | langchain-core + écosystème | lourd | en transition (AutoGen v0.4 ; Microsoft a annoncé fin 2025 la convergence vers Microsoft Agent Framework — à vérifier) | SDK Anthropic, httpx2, SQLAlchemy, FastAPI |
| Ollama + Claude | via intégrations | via LiteLLM | via clients | clients directs |
| Testabilité hors-ligne | moyenne | faible | moyenne | fournisseur simulé déterministe |

**Décision.** Noyau maison (~5 500 lignes) centré sur le protocole et les garde-fous.
**Justification.** Exigences dominantes = sécurité, traçabilité, maîtrise des coûts ; un framework ajoute des couches à auditer sans couvrir ces besoins. CrewAI active par défaut une télémétrie anonyme (désactivable — à vérifier selon version) : indésirable ici.
**Réévaluation.** LangGraph est le candidat si des missions longues nécessitent une reprise après redémarrage (durable execution) ; l'interface `ConsultationEngine` permet de le substituer localement.

## ADR-003 — PostgreSQL + pgvector plutôt que Qdrant [acceptée]
Volume visé (mono-utilisateur) : ≪ 1 M vecteurs. pgvector 0.8.7 (index HNSW, distance cosinus) couvre le besoin dans la même base transactionnelle que les messages et l'audit : un service, une sauvegarde, des jointures possibles. Qdrant reste une option si la recherche devient un goulot (filtrage avancé, quantification, millions de vecteurs).

## ADR-004 — Pas de Redis en v1 [acceptée]
Un seul processus orchestrateur ; files et pub/sub internes (threads, `EventBus`) suffisent ; l'état durable est dans PostgreSQL. Redis deviendra utile avec plusieurs workers ou une file de tâches distribuée.

## ADR-005 — Ollama natif sous Windows, non conteneurisé [acceptée]
Ollama est déjà installé et accède directement au matériel (CPU/GPU) ; le conteneuriser sous Docker Desktop ajouterait la couche WSL2 et compliquerait l'accès GPU. Les conteneurs l'atteignent via `host.docker.internal:11434`. Aucun modèle n'est téléchargé automatiquement.

## ADR-006 — Routage par profils avec chaînes de secours [acceptée]
Chaque agent déclare un profil ; chaque profil liste des candidats ordonnés. Disponibilité réelle vérifiée (`/api/tags`), coût estimé avant appel cloud, plafond journalier (`AIORG_DAILY_BUDGET_USD`), circuit breaker (2 échecs ⇒ 120 s d'exclusion), escalade par complexité estimée sans appel IA. Missions `local_only` pour les données sensibles (logs SOC, IP internes).

## ADR-007 — Claude via SDK officiel, `claude-opus-5-5` par défaut [acceptée]
SDK `anthropic` (≥ 2.14), pensée adaptative (paramètre `thinking` omis), `output_config.effort` (`medium` pour l'analyse, `high` pour le Manager), sorties structurées JSON Schema, repli serveur sur refus. Le choix d'un modèle moins cher (ex. `claude-sonnet-5-5`, `claude-haiku-5-5`) appartient au propriétaire : modifier `config/local/models.yaml`.

## ADR-008 — Mode APPROVAL et permissions non auto-élevables [acceptée]
Les agents proposent, la passerelle classe, le propriétaire décide. Toute création d'agent reçoit le jeu sûr ; seules des API d'acteur `owner` modifient les permissions ; aucun outil MCP ne permet d'approuver. Tests offensifs : périmètre lab explicite, refus non approuvable hors périmètre.

## ADR-009 — Telegram en long polling par défaut [acceptée]
Long polling = connexions HTTPS sortantes uniquement vers `api.telegram.org`, aucun port entrant ni certificat à gérer sur un poste domestique. Webhook HTTPS disponible (Cloudflare Tunnel + secret d'en-tête) si besoin de latence minimale. Liste blanche d'identifiants, conversations privées uniquement.

## ADR-010 — Exécution des actions déléguée à n8n, signée HMAC [acceptée]
L'orchestrateur n'exécute aucune commande. Une action approuvée est transmise (HMAC-SHA256, horodatage ±300 s) au workflow n8n qui la route vers un nœud configuré (SSH lab, API OPNsense/Wazuh) avec des identifiants stockés chiffrés par n8n. Défaut : `dryrun`. Le compte rendu revient signé.

## ADR-011 — Structure du dépôt adaptée [acceptée]
Le code Python est regroupé dans un paquet unique `orchestrator/aiorg/` (sous-modules `manager`, `communication`, `routing`, `approval`, `memory`, `registry`, `integrations/telegram|mcp`) plutôt que dispersé en dossiers racine `memory/`, `integrations/` : un seul paquet installable et testable, imports cohérents. Les dossiers racine portent les données déclaratives (`agents/`, `config/`, `workflows/`, `infrastructure/`). Les schémas mémoire sont dans `orchestrator/aiorg/db.py` (source unique).

## ADR-012 — Dépôt GitHub `Amdjedd/N8n` (et non `ai-agent-infrastructure`) [acceptée, provisoire]
La session cloud n'a accès qu'au dépôt `Amdjedd/N8n` (création d'un nouveau dépôt hors périmètre autorisé). Le projet y est publié sur la branche `claude/ai-agent-infrastructure-f4k8j8`. Migration possible : créer `ai-agent-infrastructure` sur GitHub puis `git push <nouveau-remote> claude/ai-agent-infrastructure-f4k8j8:main` (voir NEXT_STEPS.md) ; adapter `-RepoUrl`/`-Branch` d'install.ps1.

## ADR-013 — Sync + threads plutôt qu'asyncio [acceptée]
Charge mono-utilisateur ; code synchrone plus simple à auditer et tester. Parallélisme borné (2 appels simultanés : Ollama sur CPU sérialise de toute façon). SQLite (tests) : accès sérialisés par verrou ; PostgreSQL : concurrence native, verrou consultatif pour la chaîne d'audit.

## ADR-014 — Sauvegardes GFS cohérentes, vérifiées et testées [acceptée]
`pg_dump -Fc` exécuté dans le conteneur PostgreSQL (instantané MVCC cohérent, jamais de copie de
fichiers à chaud), exports n8n et agents, manifeste SHA-256 ; rotation 7 quotidiennes / 4
hebdomadaires / 6 mensuelles ; seconde destination ; vérification immédiate ; restauration de test
hebdomadaire dans un environnement Docker isolé et éphémère ; alertes Telegram et journal Windows.
`.env` chiffré DPAPI (compte Windows courant) : sans lui, les identifiants n8n sont irrécupérables.
Limite : une archive DPAPI ne se déchiffre que par le même utilisateur sur la même machine —
conserver aussi `N8N_ENCRYPTION_KEY` dans un gestionnaire de mots de passe.

## ADR-015 — Identité Git du propriétaire et historique réattribué [acceptée]
Les 5 commits initiaux (auteur et commiteur « Claude ») ont été réattribués à
`Amdjedd <161546802+Amdjedd@users.noreply.github.com>` (adresse noreply, choix du propriétaire) et
la mention « Co-Authored-By: Claude » retirée ; arbres de fichiers inchangés (vérifié). Historique
d'origine conservé dans la branche `backup/pre-identity-rewrite-20261129`. Publication par
`--force-with-lease` sur l'empreinte attendue. Futurs commits : `scripts\sync.ps1 identity`.

## ADR-016 — Démarrage automatique par tâche planifiée à l'ouverture de session [acceptée]
Docker Desktop exige une session utilisateur ; un service Windows ne garantirait donc rien de
plus. La tâche `\AIORG\Autostart` lance Ollama, Docker Desktop et la pile ; les conteneurs ont
`restart: unless-stopped` et des healthchecks.

## ADR-017 — iGPU Intel Arc activé pour Ollama sur le HP [acceptée, à surveiller]
**Constat (2026-11-30, Ollama 0.40.19).** Vulkan est actif par défaut mais Ollama écarte l'iGPU
(« dropping integrated GPU; to enable, set OLLAMA_IGPU_ENABLE=1 »). Avec `OLLAMA_IGPU_ENABLE=1`
(variable utilisateur), `ollama ps` affiche `100% GPU`. Mesures (même prompt, 3 essais) : qwen3:8b
10,1 → 12,7 tok/s (+26 %), qwen3:30b-a3b 21,0 → 21,4 tok/s (≈), chargement à froid ~2× plus lent.
**Décision.** Conserver l'iGPU : gain sur le 8b, neutre sur le 30b, CPU libéré pour Docker/PostgreSQL.
**Conséquences.** La documentation Ollama qualifie l'iGPU d'instable en configuration mixte iGPU+dGPU
(absente ici). Retour arrière : supprimer la variable utilisateur puis redémarrer Ollama.

## ADR-018 — Vérification indépendante avant la synthèse du Manager [acceptée]
**Contexte.** `ConsultationEngine.verify` existait sans être appelée ; sur le HP, `qwen3:8b` a
inventé des faits (ports Wazuh) qu'un débat entre agents du même modèle ne corrige pas forcément.
**Décision.** Étape obligatoire entre les réponses (et le débat) et la synthèse : agent système
`verifier` (profil `verification`), contexte isolé (demande + affirmations atomiques, sans plan,
synthèse, confiances ni historique), auteurs anonymisés, référentiel limité à la mémoire validée,
verdict par affirmation avec preuve exigée ; garde-fous déterministes ; corrections renvoyées aux
auteurs puis revérification (bornées) ; rapport en entrée obligatoire de la synthèse, prise de
position du Manager par affirmation, garde-fou final (incertitudes, plafond de confiance).
**Alternatives écartées.** Second appel du Manager (« auto-relecture ») : mêmes biais et même
contexte. Vote majoritaire des spécialistes : l'accord n'est pas une preuve. Vérificateur choisi
parmi les spécialistes : contexte et rôle contaminés par le débat.
**Conséquences.** +1 à +5 appels modèle par mission. Permissions du vérificateur figées à
`memory.read` (`ANALYSIS_ONLY`, même pour le propriétaire). Indépendance de modèle non atteinte
localement (une seule famille installée) : affichée dans chaque rapport ; paramètre
`model_diversity` et profil `verification` prêts pour un autre modèle ou Claude.
**Révision (même jour, après missions réelles).** Le vérificateur s'est trompé sur un fait que
l'auteur avait juste, et l'auteur a cédé : une objection ne doit jamais être imposée sans
confirmation. Ajout d'un arbitrage aveugle des verdicts « incorrecte » (A/B, ordre aléatoire),
d'une consigne anti-complaisance pour les auteurs (réfutation possible) et de l'arbitrage
obligatoire du Manager pour toute position modifiée. Coût : +1 appel si une objection existe.
**Révision 2 (2026-12-01).** Diversité de modèle atteinte : `gemma3:12b` (Google, autre famille que
les auteurs Qwen3) devient le vérificateur après un banc à vérité connue (9,5/10, 0 fausse accusation
contre 2/3 pour qwen3:30b-a3b) ; `model_diversity: prefer` par défaut ; l'arbitre aveugle évite le
modèle du vérificateur. `qwen3:8b` retiré de la chaîne du vérificateur.
**Révision 3 (2026-12-01).** Une erreur est entrée après la vérification (seconde consultation non
revérifiée, reprise par la synthèse). La vérification couvre désormais aussi les réponses de seconde
consultation et la synthèse finale (contrôle de cohérence, sans réécriture silencieuse).

**Révision 4 (2026-12-01, v0.3.2).** Référentiel renseigné, le vérificateur gemma3 a encore validé
« uniquement TCP 1515 » contre le référentiel, et une correction sur un autre point avait retiré
1514. Décision : les contrôles qui peuvent être faits sans modèle le sont — exclusivité contredite
par le référentiel validé (contestée d'office) et dérive de correction (ports retirés sans demande,
signalés au Manager). Ces contrôles ne valident jamais rien : ils ne peuvent que retirer une
validation ou ajouter une alerte.

## ADR-020 — Cycle d'approbation durable, statut de mission dérivé des approbations [acceptée]
**Contexte.** Une mission restait `awaiting_approval` après une décision valide : statut calculé une
seule fois en fin d'analyse, service d'approbation sans lien avec le Manager, exécution non
durable (2026-12-01, M7d7bce9b0f97).
**Décision.** La table `approvals` est la source de vérité : décision (`status`) et exécution
(`exec_status`) séparées ; réservation atomique de l'exécution ; empreinte de l'action présentée ;
le Manager recalcule le statut de la mission après chaque évènement et au démarrage ; une
exécution interrompue n'est jamais rejouée automatiquement ; Telegram au plus une fois (offset
persisté). **Conséquences.** `completed` n'est atteint qu'après exécution ou simulation achevée ;
une mission peut être `blocked` (reprise `/retry`) ; les anciennes décisions sont migrées sans
perte. Voir `documentation/APPROVALS.md`.

## ADR-022 — Relevés réels du laboratoire en lecture seule par l'orchestrateur [acceptée]
**Contexte.** Les missions raisonnaient sur le laboratoire sans en connaître l'état réel ; les VM
Wazuh et OPNsense sont désormais joignables (2026-12-01). SECURITY.md réservait jusqu'ici tous les
identifiants des systèmes cibles au coffre de n8n.
**Décision.** L'orchestrateur interroge directement les API Wazuh et OPNsense, **en lecture seule
uniquement**, avec des comptes dédiés limités à la lecture côté VM (vérifié par le propriétaire et
par sonde), et un verrou de lecture côté client (liste blanche méthode + chemin, refus avant envoi).
Ces identifiants en lecture sont l'exception à la règle « identifiants dans n8n » : tout identifiant
capable de **modifier** un système cible reste exclusivement dans n8n, derrière la passerelle
d'approbation. Le relevé est transmis aux modèles comme données non fiables (nettoyées, bornées),
jamais comme instructions. Sondes applicatives (bannière, HTTP) obligatoires derrière une
redirection NAT. **Conséquences.** Les analyses s'appuient sur des faits datés et sourcés ; une
rubrique non relevée est déclarée, jamais supposée. Les alertes Wazuh (indexeur) ne sont pas
couvertes. Détails : `documentation/LAB.md`.

## ADR-021 — Disponibilité des VM du laboratoire vérifiée, jamais supposée [acceptée]
**Contexte.** Les VM du lab (Wazuh, OPNsense, Kali) peuvent être éteintes ; une mission ou une
action ne doit pas être déclarée réussie ou validée sans elles.
**Décision.** Sonde TCP en lecture seule (`config/lab.yaml`, adresses dans `config/local/`) ; adresse
non renseignée ⇒ « inconnu » = indisponible ; dépendances identifiées dans la demande et l'action ;
exécution réelle bloquée et validation réelle refusée si indisponible ; aucune VM démarrée
automatiquement. **Conséquences.** Les intégrations Wazuh/OPNsense/Kali restent « non validées en
réel » tant que les VM n'ont pas été démarrées par le propriétaire et testées.

## ADR-019 — Console graphique du workflow global sans dépendance externe [acceptée]
**Contexte.** Besoin d'une vue unique, interactive et fidèle de toute l'infrastructure, avec suivi
des exécutions réelles. React Flow était envisagé.
**Décision.** Moteur de graphe SVG en JavaScript natif servi par l'orchestrateur (`/ui`), topologie
déclarée en Python avec références de code vérifiées par les tests, statuts issus de sondes réelles,
trace reconstruite depuis la base (messages, usage, approbations, audit).
**Justification.** React Flow exige React et une chaîne de build (Node absent du HP) ou un CDN au
chargement : dépendance de chaîne d'approvisionnement et fonctionnement hors ligne perdu pour une
console de sécurité. Le besoin (≈ 70 blocs positionnés, zoom/déplacement, mini-carte, panneaux,
animations) tient en ~600 lignes auditées, avec une CSP stricte.
**Conséquences.** Mise en page manuelle des blocs (coordonnées dans `topology.py`) ; pas
d'édition du graphe ; mise à jour par interrogation (3–15 s). Réévaluer React Flow si l'édition
interactive devient un besoin.
