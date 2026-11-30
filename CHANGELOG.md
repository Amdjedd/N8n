# Changelog

Format : [Keep a Changelog](https://keepachangelog.com/fr/1.1.0/) · versionnement sémantique.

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
