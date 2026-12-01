# Changelog

Format : [Keep a Changelog](https://keepachangelog.com/fr/1.1.0/) · versionnement sémantique.

## [0.5.0] — 2026-12-01 — relevés réels du laboratoire en lecture seule

### Ajouté
- **Intégrations Wazuh et OPNsense en lecture seule** (`aiorg/lab/observers.py`, ADR-022,
  `documentation/LAB.md`) : version, démons, agents, journaux du serveur et conformité SCA (Wazuh) ;
  état du système, interfaces, synthèse du journal du pare-feu (OPNsense).
- **Verrou de lecture** côté client (`aiorg/lab/readonly.py`) : liste blanche (méthode, chemin),
  refus avant tout envoi réseau ; aucune méthode d'écriture exposée ; secrets lus dans
  l'environnement, jamais journalisés ; valeurs issues des VM nettoyées et bornées (injection).
- **Missions** : relevé réel des VM joignables dont dépend la demande, transmis comme DONNÉES aux
  spécialistes et au vérificateur ; message du Manager, audit `lab.observation`, section
  « Observations réelles du laboratoire » dans le rapport, incertitude `[Observation]` pour toute
  rubrique non relevée.
- **Sondes applicatives** (`probe: banner|http|https`) : une réponse du service est exigée ; corrige
  le faux « joignable » des redirections NAT VirtualBox.
- Commande `/observe <wazuh|opnsense>`, API `GET /lab/observations/{vm}`.
- Variables `WAZUH_API_*`, `OPNSENSE_API_*` (`.env`, transmises au conteneur), rubriques `probe`,
  `api`, `observations` dans `config/lab.yaml`.

### Modifié
- Tests isolés de la configuration locale du poste (`AIORG_LOCAL_CONFIG_DIR`) : jamais d'adresse
  réelle de VM ni de secret dans les tests.
- SECURITY.md : les identifiants en lecture seule du lab sont l'exception (ADR-022) ; tout
  identifiant capable de modifier reste dans n8n.

### Laboratoire (avant v0.5.0, même journée)
- Laboratoire : adresses des VM renseignées localement ; sonde réelle : Kali joignable, Wazuh et
  OPNsense injoignables (réseau interne VirtualBox `LAB_LAN`) ; redirections NAT `127.0.0.1`
  ajoutées (sans effet tant que les invités ne configurent pas leur carte NAT) ; faux positif TCP
  des redirections VirtualBox documenté (`documentation/APPROVALS.md` §6).
- Laboratoire : OPNsense joignable depuis l'orchestrateur (carte NAT configurée par le propriétaire,
  HTTP) ; compte API en lecture seule vérifié (GET : 200 pour les lectures autorisées, 403 sinon,
  401 pour une clé invalide).
- Laboratoire : Wazuh joignable (v4.14.9) ; compte API en lecture seule vérifié (politique effective :
  16 actions de lecture, aucune écriture) ; `/lab` en production : les trois VM `up`.

## [0.4.0] — 2026-12-01 — cycle d'approbation durable et disponibilité du laboratoire

### Corrigé
- **Mission bloquée en `awaiting_approval` après une décision valide** (M7d7bce9b0f97, approbation
  #4). Cause : le statut d'une mission n'était calculé qu'à la fin de l'analyse ; le service
  d'approbation n'avait aucun lien avec le Manager ; ni décision, ni expiration, ni redémarrage ne
  faisaient évoluer la mission. Désormais `ApprovalService` rend la main au Manager
  (`Manager.reconcile`) après chaque décision, exécution, expiration, compte rendu et au démarrage ;
  le statut est dérivé des approbations (`documentation/APPROVALS.md`).

### Ajouté
- Cycle d'exécution durable : `exec_status` (`queued`, `running`, `simulated`, `executed`,
  `dispatched`, `failed`, `blocked`, `interrupted`), réservation atomique (idempotence), statuts de
  mission `approved`, `executing`, `blocked`, `rejected`, `expired`, `cancelled` ; `completed`
  uniquement après exécution (ou simulation) achevée.
- Empreinte SHA-256 de l'action présentée (`action_hash`), portée par les boutons Telegram,
  revérifiée à la décision et avant exécution : action modifiée ⇒ nouvelle approbation.
- Refus explicites : double approbation, décision tardive après expiration, bouton périmé, mission
  supprimée ou arrêtée (demandes annulées), agent approbateur ; tous audités.
- Reprise au démarrage (`Manager.recover`) : décisions non exécutées reprises, exécutions
  interrompues jamais rejouées, missions orphelines closes, décisions antérieures migrées,
  notification Telegram.
- Telegram : offset persisté (pas de rejeu), file des notifications non remises, notification de
  l'état réel de la mission, commandes `/retry`, `/lab`, `/rerun`, `/testapproval`.
- Détection des VM du laboratoire (`config/lab.yaml`, `aiorg.lab.LabMonitor`) : sonde TCP en
  lecture seule, aucune VM démarrée ; dépendances de mission et d'action ; exécution bloquée et
  validation réelle refusée si une VM est indisponible ; API `GET /lab`, `POST /approvals/{id}/retry`.
- Migration additive du schéma au démarrage (`Database._add_missing_columns`).
- 26 tests `test_approval_lifecycle.py` (18 scénarios demandés et compléments) et un test de
  migration sur PostgreSQL.

### Validé en réel (HP)
- Migration de la base de production ; #4 ⇒ `simulated`, M7d7bce9b0f97 ⇒ `completed`.
- Approbation (#5) et refus (#6) depuis Telegram, boutons émis avant un redémarrage de
  l'orchestrateur : transitions `awaiting_approval → approved → executing → completed` et
  `awaiting_approval → rejected`, chaîne d'audit intègre.

## [0.3.2] — 2026-12-01 — référentiel renseigné, garde-fous d'exclusivité et de dérive

### Ajouté
- Garde-fou **exclusivité contredite par le référentiel** : une affirmation exclusive (« uniquement »,
  « seulement »…) qui cite un port associé, dans la même proposition du référentiel validé, à
  d'autres ports qu'elle omet n'est jamais « vérifiée » : elle devient « contestée », avec la
  correction et la trace `guards` (mission M7d7bce9b0f97 : « uniquement TCP 1515 » validé malgré
  le référentiel « 1514 événements, 1515 enregistrement »).
- Garde-fou **dérive de correction** : les ports présents avant une correction, absents après, et
  que la demande de correction ne visait pas, sont signalés (`CorrectionOutcome.dropped`) au
  Manager (arbitrage explicite), dans les incertitudes (confiance ≤ 0,75) et dans le rapport
  (mission M7d7bce9b0f97 : réponse juste 1514/1515, correction demandée sur l'ICMP, 1514 retiré).

### Corrigé
- Référentiel transmis au vérificateur : un fait inscrit par `/reference` (titre = début du fait)
  n'est plus dupliqué ; les propositions sont découpées sur le contenu brut de chaque élément
  (mission Mc4a5b2b16a9c : la jonction « titre: contenu » avait associé 55000/tcp, l'API REST, à
  l'enregistrement des agents).

### Mesuré (HP, référentiel renseigné, même mission piégée)
- M7d7bce9b0f97 (avant garde-fous) : ❌ « uniquement TCP 1515 » ; Mc4a5b2b16a9c (garde-fous) :
  ⚠ exclusivité « uniquement 1514 » détectée 2 fois et corrigée, mais 55000 ajouté (défaut
  ci-dessus) ; Mcddee5d0137c (correctif) : ✅ 1514 + 1515.

## [0.3.1] — 2026-12-01 — vérificateur d'une autre famille de modèles

### Modifié
- `gemma3:12b` installé (accord du propriétaire, 8,2 Go) et mesuré : 6,2–7,6 tok/s, 7,8–8,4 Go,
  chargement 11 s ; banc de qualité à vérité connue (10 affirmations × 3) : 9,5/10 et aucune fausse
  accusation, contre 9,3/10 et une fausse accusation dans 2 essais sur 3 pour `qwen3:30b-a3b`.
- Profil `verification` : gemma3:12b → qwen3:30b-a3b → qwen3:14b → Claude (`qwen3:8b` retiré) ;
  `model_diversity: prefer` par défaut ; l'arbitre aveugle évite le modèle du vérificateur.
- Console : bloc `gemma3:12b` dans la zone IA.

### Ajouté
- `/reference <fait>` (propriétaire uniquement, audité) : alimente le référentiel validé fourni au
  vérificateur ; `/reference` seul le liste. Jusqu'ici, seul un rapport de mission entier pouvait
  être validé (erreurs comprises).

### Corrigé
- Contrôle final : seules les affirmations vérifiées servent de référence ; les « corrections » du
  vérificateur ne sont plus transmises (mission M329624a545da : une correction fausse avait été reprise).
- Synthèse de repli (sans modèle) affichée avec la confiance moyenne des auteurs (0,95 observé) :
  plafonnée à 0,5.
- Sur le HP (réglage local non versionné) : délai Ollama porté à 1 200 s, la synthèse de
  qwen3:30b-a3b ayant expiré à 600 s pendant une mission réelle.
- Réponses des spécialistes tronquées (4 096/4 096 tokens, réflexion qwen3) : JSON brut transmis au
  vérificateur comme « affirmation », puis réponse vide après correction. Contexte Ollama 16 384,
  profil `analysis` à 8 000 tokens, récupération des champs complets d'un JSON tronqué
  (`salvage_agent_json`), correction vide ⇒ échec de correction et position précédente conservée.
- Erreur introduite **après** la vérification (mission M7cc0071c546d : seconde consultation non
  revérifiée, synthèse « autoriser uniquement 1514 » à 0,95) : revérification des secondes
  consultations et **contrôle de cohérence de la synthèse** (`final_check`) ; conclusions
  incorrectes en incertitudes, confiance plafonnée, verdict négatif, trace `final_check`.

## [0.3.0] — 2026-11-30 — vérification indépendante et workflow global

### Ajouté
- **Vérification indépendante** intégrée au cycle du Manager (ADR-018,
  `documentation/VERIFICATION.md`) : après les réponses et le débat, avant la synthèse.
  - Agent système `verifier` (`agents/verification/verifier.yaml`, profil `verification`) :
    contexte isolé, auteurs anonymisés (identifiants et noms masqués dans le texte), référentiel
    limité à la mémoire collective validée, verdict par affirmation (vérifiée / contestée /
    incorrecte / non vérifiable ; fait / hypothèse / recommandation), contradictions, hypothèses
    non vérifiées, informations manquantes.
  - Garde-fous déterministes : « vérifiée » sans preuve rétrogradée, affirmations non examinées,
    « incorrecte » sans correction ; retour systématique à l'auteur.
  - Corrections demandées aux auteurs (`correction_request` → `correction`), revérification d'un
    tour, délai (`timeout_s`) et échec traités sans masquer l'absence de vérification.
  - Synthèse : rapport en entrée obligatoire, `verification_disposition` (accepted / corrected /
    rejected / uncertain), garde-fou final (incertitudes, désaccords visibles, plafond de confiance).
  - Rapport de mission : section « 4. Vérification indépendante » rendue depuis le rapport du
    vérificateur ; audit `verification.completed` ; `missions.result.verification`.
  - Routeur : préférence de diversité de modèle (`prefer_not`, `model_diversity`).
- **Console de supervision** `http://127.0.0.1:8800/ui` (ADR-019, `documentation/WORKFLOW.md`) :
  un seul grand workflow global (≈ 70 blocs, 9 domaines A–I), statuts issus de sondes réelles,
  agents du registre, embranchements conditionnels, boucles de correction, circuit d'approbation,
  erreurs ; zoom, déplacement, mini-carte, recherche, panneau de détails (code réel, sous-processus,
  connexions, activité) ; trace d'exécution relue depuis la base (qui reçoit quoi, quel modèle,
  dialogues entre agents, vérification, corrections, approbations, fin) en direct ou rejouée.
  Sans dépendance externe, CSP stricte, lecture seule, jeton Bearer.
- `POST /supervision/heartbeat` ; `backup.ps1` et `verify-backup.ps1 -RestoreTest` y signalent
  leur résultat (au mieux, sans jamais bloquer une sauvegarde). `scripts\ui.ps1 -CopyToken`.
- Tests : 35 nouveaux (vérification, arbitrage, console, diversité de modèle) — 137 réussis, suite
  complète exécutée contre PostgreSQL + pgvector jetable.

### Corrigé (révélé par la mission réelle M505ff9bb39b4 sur le HP)
- Revérification en échec : sortie du vérificateur tronquée à 6 000 tokens (réflexion qwen3).
  Profil `verification` à 12 000 tokens, contexte Ollama dédié (`verification.num_ctx` 16 384,
  `LLMRequest.num_ctx`), récupération des verdicts complets d'une sortie tronquée, troncature signalée.
- Historique du tour 1 modifié par un échec du tour 2 (objets partagés) : copies indépendantes.
- Échec de revérification invisible dans la synthèse : incertitude ajoutée, confiance ≤ 0,75.
- Réponses partiellement en anglais : consigne de langue française dans les protocoles des
  spécialistes et du vérificateur.
- Références précises (section, contrôle, révision) citées de mémoire comme preuve : marquées
  « non vérifiée » sauf présence dans le référentiel validé.

### Corrigé (révélé par la mission réelle M6957e920cf77 : la vérification avait imposé une erreur)
- **Arbitrage aveugle** (`blind_arbitration`) : tout verdict « incorrecte » est réexaminé par un
  second appel (versions A/B, ordre aléatoire, origine masquée) avant toute correction ; une objection
  non confirmée n'est jamais imposée à l'auteur.
- Demande de correction : l'auteur est averti que le vérificateur peut se tromper, maintient sa
  position si elle est exacte et peut réfuter l'objection (`rebuttal`).
- Raccourci « single » supprimé dès qu'une position change après objection : le Manager arbitre
  entre version d'origine et version révisée.
- Ordre des affirmations consolidées rendu déterministe (dépendait de l'ordre d'un ensemble).

### Modifié
- Registre : `SYSTEM_AGENTS` (Manager, vérificateur) exclus des spécialistes planifiables et de
  `/consult`/`/debate` ; `ANALYSIS_ONLY` (vérificateur) : aucune permission élevée possible ;
  agents système non désactivables ni supprimables.
- `SpecialistAgent.verify` (jamais appelé) remplacé par `SpecialistAgent.correct`.

## [0.2.1] — 2026-11-30 — première installation réelle sur le HP

### Corrigé (défauts invisibles dans le cloud, révélés sous Windows / services réels)
- `install.ps1` : le rapport final était vidé par le réimport de `Common.psm1` dans les sous-scripts
  (rapport « 0 échec » et code 0 malgré des FAIL). Sous-scripts exécutés en processus enfant
  (`Invoke-AiorgScript`), aussi dans `backup`, `restore`, `update`, `sync`.
- `verify-backup.ps1` : sous PowerShell 5.1, `@(... | ConvertFrom-Json).Count` valait 1 → toute
  sauvegarde échouait (« 1 workflow < 4 attendus »).
- Accents corrompus dans les journaux des tâches planifiées (sortie native décodée en OEM 850) et
  dans `status.ps1` (lecture ANSI de fichiers UTF-8).
- Manifeste : liste des images Docker (`compose images --format` n'accepte que `table|json`).
- Alertes Windows : la source `AIORG` exige une création administrateur unique ; l'échec n'est plus
  silencieux (`status.ps1`, `register-tasks.ps1` le signalent avec la commande à exécuter).
- Telegram : le bot ne recevait **aucun** message (conflit du paramètre `timeout` de `getUpdates`
  avec le délai HTTP) ; les autres appels n'avaient plus de délai HTTP (`timeout=None`).
- `/show` et `/report` sans identifiant : dernière mission au lieu de « Mission introuvable ».
- Autotest `--live` : faux négatif avec les modèles « thinking » (qwen3) ; `diagnose.ps1` nomme le
  sous-test en échec et renvoie un code de sortie non nul.

### Ajouté
- Tests de régression (Telegram long polling, `/show` sans identifiant) : 102 tests.

## [0.2.0] — 2026-11-29

### Ajouté
- Sauvegardes GFS (7/4/6) : `backup.ps1` réécrit (dumps cohérents, exports n8n et agents, `.env`
  chiffré DPAPI, manifeste SHA-256, copie externe, verrou, journalisation, alertes).
- `verify-backup.ps1` (intégrité, lisibilité des dumps, restauration de test isolée) ;
  `restore.ps1` (test par défaut ; production en une transaction, sauvegarde préalable).
- `register-tasks.ps1` (démarrage automatique, sauvegarde quotidienne, test de restauration
  hebdomadaire), `status.ps1` (état de tous les composants), `sync.ps1` (status/pull/push/identity).
- CLI : `python -m aiorg stats`, `agents export-all`.
- Profils `local-reasoning` et candidats DeepSeek ; détection Intel Arc dans `install.ps1`.

### Modifié
- Historique Git réattribué à Amdjedd (adresse noreply), mention de co-auteur retirée.
- Chemins des scripts compatibles Windows/Linux ; `Invoke-Native` tolère une commande absente.
- `update.ps1` : sauvegarde manuelle `pre-update` avant mise à jour ; `install.ps1` : sauvegarde
  initiale, test de restauration et tâches planifiées.

### Corrigé
- Restauration en production : l'extension `vector` (propriété du superutilisateur) n'est plus
  supprimée par `pg_restore --clean --role=…`.
- Export des agents : `docker cp` ne lit pas un tmpfs → export dans le volume de données.

## [0.1.0] — 2026-11-29

### Ajouté
- Orchestrateur `aiorg` : Manager (planification explicite/LLM/heuristique, synthèse,
  arbitrage, seconde consultation), moteur de consultation et de débat borné,
  bus de messages typés persisté et ordonné.
- Spécialistes : `cyber-expert`, `network-expert`, `dev-expert` ; catalogue de 35
  spécialistes activables ; fabrique de spécialistes dynamique (permissions sûres forcées).
- Mémoire individuelle et collective (PostgreSQL + pgvector HNSW ; repli SQLite/lexical).
- Routage des modèles : profils, chaînes de secours Ollama/Claude, escalade par complexité,
  `local_only`, circuit breaker, budgets par mission, plafond journalier.
- Approbation : politique YAML, périmètre lab, motifs destructeurs, codes de confirmation,
  expiration, exécuteurs dry-run et n8n (HMAC), gestionnaires internes (création d'agent,
  écriture en mémoire collective).
- Audit à chaînage SHA-256, arrêt d'urgence, masquage des secrets.
- Interfaces : Telegram (polling/webhook, langage naturel FR, boutons), API REST, CLI, serveur MCP.
- Infrastructure : Docker Compose (PostgreSQL 17 + pgvector 0.8.7, n8n 2.49.8, orchestrateur
  durci, cloudflared optionnel) ; 4 workflows n8n.
- Scripts Windows : install, update, start, stop, backup, restore, diagnose.
- 102 tests automatisés (dont 2 d'intégration PostgreSQL) ; CI GitHub Actions.
- Documentation : architecture, décisions, sécurité, procédure HP, Telegram, modèles, n8n, exploitation.
