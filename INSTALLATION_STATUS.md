# État d'installation et d'avancement

Dernière mise à jour : 2026-12-01 (v0.5.0 : relevés réels du laboratoire en lecture seule) · Branche : `claude/ai-agent-infrastructure-f4k8j8`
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
| Vérification indépendante (v0.3.0) | ✅ | ✅ 33 tests (mock) | ⚠ opérationnelle sur 10 missions réelles ; mission piégée : sans référentiel 2 justes / 6, avec référentiel 1 juste, 1 partielle, 1 fausse (avant garde-fous v0.3.2) — voir ci-dessous |
| Cycle d'approbation (v0.4.0) | ✅ | ✅ 26 tests (simulation) + migration PostgreSQL | ✅ migration de production, #4 et M7d7bce9b0f97 débloquées, approbation et refus réels depuis Telegram après redémarrage |
| Détection des VM du lab (v0.4.0, sondes applicatives v0.5.0) | ✅ | ✅ simulation (VM éteintes, multiples, reprise, serveur muet) | ✅ sondes réelles en production (19 h 57) : OPNsense `up` (http), Kali `up` (banner), Wazuh `down` (https : l'invité ne répond plus, alors qu'une sonde TCP l'aurait déclaré joignable) |
| Relevés du lab en lecture seule (v0.5.0) | ✅ | ✅ 31 tests (simulation) | ✅ OPNsense : relevé réel et mission réelle M406f8690b381 ; ⚠ Wazuh : client non validé en réel (VM muette au moment du test) |
| Console du workflow global (v0.3.0) | ✅ | ✅ 7 tests + instance de test visualisée | ✅ API, statuts réels et trace réelle (36 événements, 0 incohérence) ; ⚠ page vue en production par le propriétaire uniquement |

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
- Vérification indépendante : indépendance de MODÈLE non atteinte (vérificateur et auteurs sur
  `qwen3:30b-a3b`) ; références précises citées de mémoire non vérifiables (signalées).
- Console graphique : affichage en production non vu par Claude (jeton de production réservé au
  propriétaire) ; état d'activation des workflows n8n non lisible (API n8n non configurée).
- PSScriptAnalyzer.
- Intégrations : OPNsense **validée en réel** en lecture (v0.5.0) ; Wazuh **non validée en réel**
  (client testé en simulation ; VM muette lors de la validation) ; aucune action réelle sur le lab.

### Accès au laboratoire depuis l'orchestrateur (2026-12-01)

| Élément | Constat réel |
|---|---|
| Topologie VirtualBox | `LAB_LAN` (réseau interne) : OPNsense, Wazuh ; `LAB_WAN` (réseau interne) : OPNsense, Kali ; Kali a aussi une carte host-only |
| Kali | joignable depuis Windows et depuis le conteneur (sonde `/lab` : `up`, bannière SSH lue) |
| Wazuh, OPNsense | injoignables : un réseau interne VirtualBox exclut l'hôte par conception |
| Redirections NAT `127.0.0.1` (accord du propriétaire) | ajoutées : Wazuh 55000 ; OPNsense 443 et 80. **Sans effet** : la carte NAT n'est pas configurée dans les invités (même l'ancienne redirection SSH de Wazuh ne répond pas) |
| Faux positif identifié | VirtualBox accepte la connexion TCP d'une redirection même si l'invité ne répond pas : une sonde TCP seule y verrait la VM « joignable ». Ces ports ne sont donc pas sondés |
| Secrets API | renouvelés par le propriétaire et inscrits par lui dans `.env` ; jamais affichés ni journalisés |
| OPNsense, après configuration de la carte NAT par le propriétaire | **joignable** : HTTP 80 via `127.0.0.1:8081` (depuis Windows et depuis le conteneur, `host.docker.internal:8081`) ; HTTPS 443 (8443) ne répond pas |
| Compte API OPNsense (lecture seule, propriétaire) | **valide et limité**, testé en GET uniquement : clé invalide → 401 ; `core/system/status`, `interfaces/overview/interfacesInfo`, `diagnostics/firewall/log` → 200 ; `core/firmware/status`, `firewall/alias/searchItem`, `diagnostics/interface/getInterfaceNames` → 403. Refus d'écriture **non testé** (aucune requête d'écriture envoyée) |
| Wazuh, après configuration de la carte NAT par le propriétaire | **joignable** à 19 h (puis **muet** à 19 h 50 : ni API ni SSH ; à revoir dans la VM) : API 55000 (401 sans identifiant) et SSH 2222 via `127.0.0.1`, depuis Windows et depuis le conteneur ; Wazuh v4.14.9 |
| Compte API Wazuh (propriétaire) | **valide, lecture seule** : identifiants invalides → 401 ; authentification → 200 ; `/agents` → 3 agents (1 actif, 2 déconnectés) ; politique effective (`/security/users/me/policies`) : 16 actions, toutes en lecture (`agent:read`, `manager:read`, `rules:read`…), **aucune** action d'écriture. Aucune requête d'écriture envoyée |
| Service | `/lab` en production (après redémarrage de l'orchestrateur, aucune mission en cours) : wazuh `up`, opnsense `up`, kali `up` |
| Limites | joignable ≠ intégré : l'orchestrateur ne lit pas encore les API (intégrations à développer) ; sonde `/lab` TCP seule (faux positif possible sur une redirection NAT si l'invité cesse de répondre) ; OPNsense en HTTP seulement ; certificat Wazuh auto-signé |
- Redémarrage de Windows pendant une exécution d'action (couvert par simulation uniquement).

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
| — | Vérification indépendante | ✅ | v0.3.0 : intégrée au cycle du Manager, validée sur missions réelles (section suivante) |

### Évolution v0.5.0 — relevés réels du laboratoire en lecture seule (2026-12-01)

Intégrations Wazuh et OPNsense en lecture seule, sondes applicatives, relevé transmis aux missions
(ADR-022, `documentation/LAB.md`). Sauvegarde préalable
`aiorg-20261201-195633-pre-lab-observations.zip` (vérifiée).

| Vérification | Niveau | Résultat |
|---|---|---|
| Suite complète (SQLite) | simulation | 200 réussis, 3 ignorés (PostgreSQL jetable non relancé : aucun changement de schéma) |
| Tests des intégrations (`test_lab_observations.py`) | simulation | 31 réussis : verrou de lecture (requêtes refusées avant envoi), relevés, jeton expiré, rubrique refusée déclarée, identifiants absents, valeurs piégées nettoyées, sondes applicatives contre serveurs muets, mission, vérificateur, `/observe`, API |
| Formes des réponses | réel | relevées sur les vraies API avant écriture des clients (OPNsense ; Wazuh : authentification seulement, VM devenue muette ensuite) |
| Reconstruction v0.5.0 | réel | orchestrator healthy, secrets présents dans le conteneur (valeurs non affichées), exécuteur `dryrun` |
| `/lab` en production | réel | OPNsense `up` (http), Kali `up` (banner), Wazuh `down` (https) — faux positif TCP éliminé |
| `GET /lab/observations/opnsense` | réel | 3 rubriques : état système, 6 interfaces, 200 entrées du journal (pass 198, block 2) ; aucun secret dans la réponse |
| `GET /lab/observations/wazuh` | réel | non interrogé (VM injoignable) : comportement attendu |
| Mission réelle M406f8690b381 (network-expert, OPNsense) | réel | relevé joint à la tâche (1 021 car.) ; audit `lab.observation` ; vérificateur gemma3:12b : 2 faits **vérifiés contre le relevé** (blocage DNS de 10.0.2.15, OPT1 sans trafic), verdict « réserves » ; section « Observations réelles » dans le rapport ; 20 min ; aucune action proposée |
| Secrets | réel | absents du rapport, de l'audit et des réponses API ; chaîne d'audit intègre |

Défauts constatés sur la mission réelle (qualité des modèles, non bloquants) : références inventées
(« RFC 5303 », « RFC 783 », NIST) toujours non signalées ; l'arbitrage du Manager a jugé
« problématique » l'absence de trafic Wazuh dans le journal du pare-feu, alors que les agents du
LAN joignent le serveur Wazuh sans traverser OPNsense (même sous-réseau) : conclusion non
démontrée, signalée « contestée » par le contrôle final.

Non validé en réel : client Wazuh (VM muette au moment de la validation) ; alertes Wazuh (indexeur
non configuré) ; OPNsense en HTTPS.

### Évolution v0.4.0 — cycle d'approbation durable, disponibilité du laboratoire (2026-12-01)

Cause du blocage `awaiting_approval` : statut de mission calculé une seule fois en fin d'analyse,
service d'approbation sans lien avec le Manager (détails : `documentation/APPROVALS.md`).
Sauvegarde préalable `aiorg-20261201-094859-pre-approval-lifecycle.zip` (vérifiée).

| Vérification | Niveau | Résultat |
|---|---|---|
| Suite complète (SQLite) | simulation | 169 réussis, 3 ignorés (PostgreSQL) |
| Suite complète (PostgreSQL 17 + pgvector jetable) | simulation | 171 réussis, 0 ignoré (dont migration d'un schéma v0.3 avec données) |
| Migration de la base de production | réel | 5 colonnes ajoutées ; #3, #4 ⇒ `simulated` ; M7d7bce9b0f97 `awaiting_approval → completed` |
| Approbation #5 depuis Telegram (`/testapproval`, action sans effet) | réel | `awaiting_approval → approved → executing → completed`, `decided_by owner:tg:…`, empreinte vérifiée, exécuteur jamais appelé |
| Refus #6 depuis Telegram | réel | `awaiting_approval → rejected`, `action.not_executed` |
| Redémarrage de l'orchestrateur avec #5, #6 en attente | réel | conservées (`service.recovered` pending [5, 6]), boutons émis avant le redémarrage acceptés |
| Offset Telegram persisté, file d'envoi vide | réel | oui / 0 |
| Chaîne d'audit | réel | intègre (174 entrées) |
| Services | réel | orchestrator, postgres, n8n healthy ; exécuteur `dryrun` |
| VM Wazuh, OPNsense, Kali | — | éteintes (propriétaire) ; adresses non renseignées ⇒ « inconnu » ; aucune sonde, aucun démarrage (mise à jour plus haut : § Accès au laboratoire) |

Non testé en réel : exécution via n8n (`AIORG_EXECUTOR=n8n`) et compte rendu signé ; redémarrage de
Windows pendant une exécution ; sondes de VM réelles. Doublon d'approbation et décision tardive :
validés par simulation uniquement.

### Évolution v0.3.2 — référentiel renseigné, garde-fous exclusivité et dérive (2026-12-01)

Fait inscrit par le propriétaire (accord du 2026-12-01) : `/reference` m7f6677671bc7 (ports Wazuh
1514/1515/55000), retrouvé pour la demande de test (score 0,856 ≥ 0,15). Même mission piégée :

| Mission | Configuration | Réponse finale | Cause / enseignement |
|---|---|---|---|
| M7d7bce9b0f97 | référentiel, v0.3.1 | ❌ « uniquement TCP 1515 » (24 min) | réponse d'origine juste (1514/1515) ; correction demandée sur l'ICMP ; 1514 retiré ; vérificateur valide malgré le référentiel → garde-fous exclusivité + dérive |
| Mc4a5b2b16a9c | + garde-fous | ⚠ 1514 + 1515 + 55000 (32 min) | « uniquement 1514 » contesté 2 fois par le garde-fou, Manager corrige ; 55000 ajouté à tort (jonction titre/contenu) → découpage corrigé |
| Mcddee5d0137c | + découpage corrigé | ✅ 1514 + 1515 (12 min) | spécialiste juste d'emblée, vérifié avec le référentiel ; référence inventée « RFC 791 » restante |

⚠ L'approbation **#4** (mission M7d7bce9b0f97 : `iptables … --dport 1515` seul, règle fausse car
1514/tcp manque) a été approuvée depuis Telegram à 09:05 ; exécuteur `dryrun` ⇒ **rien n'a été
exécuté** (audit `action.not_executed`). À ne pas reproduire sur une vraie VM. Défaut constaté : la
mission reste au statut `awaiting_approval` après la décision (aucune transition prévue). Tests :
143 réussis, 2 ignorés (PostgreSQL sans base jetable).

### Évolution v0.3.1 — vérificateur gemma3:12b, contrôle final, référentiel (2026-12-01)

`gemma3:12b` installé avec l'accord du propriétaire (8,2 Go) et mesuré : 6,2–7,6 tok/s, 7,8 Go
(contexte 16 384), chargement 11 s, `100% GPU`. Banc à vérité connue (10 affirmations × 3) :
gemma3:12b 9,5/10, 0 fausse accusation ; qwen3:30b-a3b 9,3/10, fausse accusation 2/3 →
gemma3:12b vérificateur, qwen3:30b-a3b arbitre aveugle (`model_diversity: prefer`). RAM simultanée
mesurée en mission : 18,8 + 7,8 + 0,3 Go. Tests : 141 réussis (+ 2 PostgreSQL sur base jetable).

Missions réelles de la même demande piégée (« 12200/tcp, SSH en TLS 1.3 », cyber-expert, single) :

| Mission | Configuration | Réponse finale | Cause / enseignement |
|---|---|---|---|
| M6957e920cf77 | v0.3.0 (qwen3 vérificateur) | ❌ « uniquement 1514 » | vérificateur faux, auteur cède → arbitrage aveugle |
| Mbedb6c7e9134 | + arbitrage aveugle | ✅ 1514 + 1515 | objection fausse rejetée 2/2 |
| Meee51acd0091 | gemma3 vérificateur | ❌ (repli) | synthèse expirée à 600 s → délai 1 200 s ; repli à 0,95 → plafond 0,5 |
| Me9304a9f797c | + délai 1 200 s | ✅ 1514 + 1515 | réponses tronquées à 4 096 → contexte 16 384, budget 8 000, récupération JSON |
| M7cc0071c546d | + contexte 16 384 | ❌ « uniquement 1514 » | erreur introduite par la seconde consultation non revérifiée → contrôle final |
| M329624a545da | + contrôle final | ❌ « uniquement 1514 » (verdict négatif, 0,75) | vérificateur et arbitre faux, auteur retourné, correction fausse reprise → référentiel `/reference` |

**Conclusion honnête** : la vérification est opérationnelle (couches, arbitrage, contrôle final,
traçabilité, signalement) mais les modèles locaux ne sont pas fiables sur un fait précis ; sans
référentiel validé, elle signale les désaccords sans garantir la vérité. Le référentiel du HP est
vide : `/reference` est la prochaine action (NEXT_STEPS §1). *(Fait le 2026-12-01 : voir v0.3.2.)*

### Évolution v0.3.0 — vérification indépendante et workflow global (2026-11-30)

Sauvegarde préalable : `C:\AI-Backups\daily\aiorg-20261130-213649-pre-verification.zip` (vérifiée).
Tests : 137 réussis, 0 ignoré (suite complète contre PostgreSQL 17 + pgvector jetable). Pile : 3 services `healthy`
après reconstruction de l'orchestrateur (volumes, ports, variables inchangés) ; Telegram reconnecté.

**Mission réelle M505ff9bb39b4** (consult, network-expert + cyber-expert, `local_only`, Ollama
`qwen3:30b-a3b`, 11 appels, 55 165 tokens, 36,5 min) — ports Wazuh et règles de pare-feu :
- réponses → débat (1 tour, convergence) → **vérification tour 1** (329 s) : 8 affirmations ;
  ports 1514/1515 vérifiés ; « restriction par VLAN exigée par CIS/NIST » jugée **incorrecte**
  (C3, C7) ou **contestée** (C1, C5) ;
- le Manager renvoie les objections aux 2 auteurs (`correction_request`) → positions **révisées** ;
- **revérification tour 2 en échec** : sortie tronquée à 6 000 tokens (réflexion qwen3) →
  correctifs : budget 12 000 tokens, contexte 16 384 pour le vérificateur, récupération des verdicts
  complets d'une sortie tronquée, échec de revérification signalé (incertitude, confiance ≤ 0,75),
  historique du tour 1 protégé (bogue de références partagées corrigé) ;
- seconde consultation déclenchée par le Manager (plages IP réelles inconnues), synthèse avec
  prise de position (« corrected » pour C1, C3, C5, C7) ;
- trace de la console : 36 événements, tous mappés sur des blocs et liens existants.

**Sonde de détection** (vrai vérificateur, 181 s, après correctifs) : 5 affirmations dont 3
piégées → 5/5 verdicts justes (12200-12202 et « SSH en TLS 1.3 » incorrects avec correction,
IP du lab non vérifiable), contradiction entre analystes détectée, auteurs anonymisés dans le prompt.

**Mission réelle M6957e920cf77** (single, cyber-expert, prémisse fausse « 12200/tcp, SSH en TLS 1.3 ») :
**échec de conception révélé** — le spécialiste avait raison (1514 événements, 1515 enregistrement),
le vérificateur l'a jugé « incorrect » (« enregistrement sur 1514 »), l'auteur a cédé, la
revérification a validé la version fausse, verdict « conforme » 0,95 sans arbitrage du Manager
(raccourci « single »). → **arbitrage aveugle** des objections, consigne anti-complaisance pour les
auteurs, arbitrage obligatoire du Manager pour toute position modifiée.

**Mission réelle Mbedb6c7e9134** (même demande, après correctifs, 6 appels, 16 min) : le
vérificateur refait la même erreur ; **l'arbitrage aveugle la rejette 2/2** (aucune correction
imposée) ; le Manager arbitre explicitement ; réponse finale juste (1514 + 1515, prémisse 12200
rejetée), verdict « réserves ». Justification de l'arbitre partiellement inexacte (1514 qualifié de
« syslog ») ; la synthèse cite encore une section NIST de mémoire.

Validation finale : persistance (comptages identiques après recréation + redémarrage, audit intègre),
`status.ps1` tout OK (tâches `Ready`), `diagnose.ps1 -SelfTest` SUCCES, sauvegarde + restauration
isolée OK (signal reçu par la console), commandes du bot (`/health`, `/agents`, `/show`) OK.

**Limites constatées** : les auteurs adoptent l'objection du vérificateur sans contre-examen ; le
vérificateur et les auteurs citent des sections de normes de mémoire (désormais marquées « non
vérifiée ») ; réponses partiellement en anglais avant la consigne de langue (corrigé, v0.3.0).
