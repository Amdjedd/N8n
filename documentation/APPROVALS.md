# Cycle d'approbation, d'exécution et disponibilité du laboratoire (v0.4.0)

Ce document décrit ce qui se passe **après** l'analyse d'une mission, lorsqu'un agent propose une
action soumise à l'approbation du propriétaire (ADR-020), ainsi que la détection des VM du
laboratoire indisponibles (ADR-021).

## 1. Cause du blocage corrigé (`awaiting_approval` permanent)

Jusqu'à v0.3.2, le statut d'une mission était calculé **une seule fois**, à la fin de
`Manager.run_mission` : `awaiting_approval` si une action exigeait une approbation. Le service
d'approbation (`ApprovalService`) enregistrait ensuite la décision et appelait l'exécuteur, mais il
ignorait tout des missions : **aucun chemin de code ne rendait la main au Manager**. Ni la
décision, ni l'expiration, ni un redémarrage ne faisaient évoluer la mission. De plus, décision et
exécution étaient enchaînées en mémoire sans état durable : un arrêt entre les deux perdait
l'exécution (ou risquait de la rejouer).

Constat réel : mission M7d7bce9b0f97, approbation #4 approuvée depuis Telegram (simulée en
dry-run), mission restée `awaiting_approval`. Au premier démarrage de v0.4.0, la reprise a migré
#4 (`exec_status = simulated`) et la mission est passée à `completed` (audit `mission.status`).

## 2. Deux axes d'état

| Axe | Colonne | Valeurs |
|---|---|---|
| Décision du propriétaire | `approvals.status` | `pending` → `approved` · `rejected` · `expired` · `cancelled` (mission arrêtée ou supprimée) · `invalidated` (action modifiée) |
| Exécution | `approvals.exec_status` | `queued` → `running` → `simulated` (dry-run) · `executed` · `dispatched` → (compte rendu n8n) `executed` / `failed` · `failed` · `blocked` (VM indisponible, arrêt d'urgence) · `interrupted` (redémarrage pendant l'exécution) |

Colonnes ajoutées par migration additive au démarrage (jamais de suppression) : `action_hash`,
`exec_status`, `exec_attempts`, `exec_started_at`, `exec_finished_at`.

## 3. Statut de la mission (dérivé, source de vérité : les approbations)

Après chaque décision, exécution, expiration, compte rendu ou redémarrage, l'`ApprovalService`
appelle `Manager.reconcile(mission)`, qui recalcule le statut :

```
awaiting_approval ──décision──▶ approved ──réservation──▶ executing ──▶ completed
        │                                                   │            partial  (une partie refusée/expirée)
        ├──refus────▶ rejected                              ├──▶ failed  (exécuteur en échec, interruption)
        ├──TTL──────▶ expired                               └──▶ blocked (VM éteinte, arrêt d'urgence) ──/retry──▶ executing
        └──/stop────▶ stopped (demandes annulées)
```

Priorité : `executing` > `approved` > `awaiting_approval` > `blocked` > états finaux. **Une
approbation ne termine jamais une mission** : `completed` n'est atteint qu'après une exécution
achevée (réelle, transmise et confirmée, ou simulée en dry-run). Chaque transition est auditée
(`mission.status` : de, vers, motif), tracée dans le bus (message du Manager au propriétaire) et
reportée dans le rapport (section « 10. Suivi des approbations et de l'exécution »). Telegram est
notifié de l'état réel pour les états finaux et `blocked`.

## 4. Sécurité

| Exigence | Mécanisme |
|---|---|
| Identité de l'approbateur | `Actor.kind == "owner"` obligatoire ; Telegram : liste blanche `TELEGRAM_ALLOWED_USER_IDS`, chat privé ; `decided_by` = `owner:tg:<id>` |
| Agent qui s'approuve | refus (`PermissionDenied`), audit `approval.forbidden` ; idem pour `/retry` |
| Association à la mission | la mission doit exister et ne pas être arrêtée/en échec, sinon demande `cancelled` |
| Action exacte | empreinte SHA-256 (mission, agent, type, action, risque) calculée à la soumission, portée par les boutons (12 caractères), revérifiée à la décision (`invalidated` si différente) et avant chaque exécution (`failed` « intégrité ») |
| Double approbation, réponse tardive | mise à jour conditionnelle `pending → …` ; second clic / doublon Telegram : « déjà approuvée… aucune nouvelle exécution » ; après expiration : « décision tardive refusée » (audit `approval.duplicate_or_late`) |
| Bouton falsifié ou ancien | bouton sans empreinte ou empreinte différente : refusé (`approval.stale_button`) ; risque élevé : code de confirmation |
| Exécution sans approbation | l'exécution exige `status = approved` ET la réservation atomique `queued|blocked → running` |
| Dry-run | l'exécuteur est choisi par `AIORG_EXECUTOR`, jamais par l'approbation ; en dry-run le résultat est forcé à `executed = false` et l'audit indique `action.not_executed` |

## 5. Idempotence et reprise

- **Réservation atomique** : `UPDATE … SET exec_status='running' WHERE status='approved' AND
  exec_status IN ('queued','blocked')` ; un seul exécutant possible, un rejeu renvoie le résultat
  existant (`idempotent: true`).
- **Redémarrage** (Docker, Windows, bot) — `Manager.recover()` au démarrage du service :
  - missions `pending`/`running` sans fil d'exécution ⇒ `failed` (« interrompue », `/rerun`) ;
  - décision enregistrée non exécutée (`queued`) ⇒ exécutée, si la décision date de moins de
    `approval_resume_hours` (24 h) ;
  - exécution `running` ⇒ `interrupted`, **jamais rejouée** (risque de double exécution) ;
  - demandes en attente conservées (elles restent valables jusqu'à leur expiration) ;
  - décisions antérieures à v0.4.0 ⇒ état d'exécution déduit du résultat enregistré ;
  - notification Telegram « ♻ Service redémarré » si quelque chose a été repris.
- **Telegram** : le dernier update traité est persisté (`telegram_offset`) : pas de rejeu après
  redémarrage (au plus une fois ; une décision perdue se refait, une décision rejouée est refusée) ;
  les notifications non remises (Telegram injoignable) sont conservées (`telegram_outbox`, 50
  max., 24 h) et renvoyées à la reconnexion.
- **n8n** : la charge utile transmise contient l'identifiant d'approbation ; le compte rendu signé
  (`/actions/{id}/result`) fait passer `dispatched` à `executed` ou `failed`. En dry-run, un compte
  rendu est conservé sans changer l'état « simulée ».

## 6. Disponibilité des VM du laboratoire (`config/lab.yaml`)

- Machines déclarées : `wazuh`, `opnsense`, `kali` (mots-clés, adresse, ports). Les adresses
  réelles se renseignent dans `config/local/lab.yaml` (non versionné).
- Sonde : connexion TCP, ou depuis v0.5.0 sonde applicative (bannière, réponse HTTP) exigeant une
  réponse du service (1,5 s), en lecture seule — `documentation/LAB.md` §3. **Aucune VM n'est
  jamais démarrée, arrêtée ni modifiée.**
- États : `up` (joignable), `down` (éteinte ou injoignable), `unknown` (adresse non renseignée) ;
  seul `up` est « disponible ».
- Avant l'analyse : dépendances identifiées dans la demande, sondées ; message du Manager dans le
  bus, audit `mission.environment`, incertitude « [Environnement] … aucune validation réelle » dans
  la synthèse, ligne « Environnement du laboratoire » dans le rapport, avertissement Telegram.
- Avant l'exécution d'une action approuvée : dépendances de l'action et de sa mission revérifiées ;
  avec un exécuteur réel, VM indisponible ⇒ `blocked`, action non exécutée, reprise par
  `/retry <id>` quand la VM répond ; en dry-run ⇒ simulation, `validated_real = false`.
- **VirtualBox** : un « réseau interne » (`intnet`) n'est pas joignable depuis l'hôte, donc pas
  depuis Docker ; utiliser une carte host-only ou une redirection NAT. Attention : une redirection
  NAT accepte la connexion TCP côté hôte **même si l'invité ne répond pas**. Une sonde TCP sur un
  port redirigé peut donc donner un faux « joignable ». Ne déclarer ces ports qu'après avoir obtenu
  une vraie réponse (bannière SSH, réponse HTTP).
- Commandes : `/lab` (état, sonde immédiate), `/retry <id>`, `/rerun <mission>` (refusée tant que
  les VM requises sont indisponibles ; `/rerun <mission> analyse` pour une analyse théorique).
  API : `GET /lab`, `POST /approvals/{id}/retry`.

## 7. Test contrôlé de bout en bout (`/testapproval`)

Crée une vraie mission dont l'unique action (`selftest.noop`, risque high) est **interne et sans
effet** : elle n'atteint jamais l'exécuteur, même configuré sur n8n. Permet de vérifier à tout
moment la chaîne notification → bouton Telegram → décision → reprise par le Manager → simulation →
audit → notification de l'état réel.

## 8. Ce qui est validé, et comment

| Élément | Niveau de preuve |
|---|---|
| 18 scénarios demandés + compléments (26 tests `test_approval_lifecycle.py`, migration PostgreSQL) | **simulation** (tests automatisés, SQLite et PostgreSQL 17 + pgvector jetable) |
| Migration du schéma de production, reprise de #4, M7d7bce9b0f97 → `completed` | **réel** (HP, 2026-12-01) |
| Approbation (#5) et refus (#6) depuis le téléphone, après redémarrage de l'orchestrateur | **réel** (HP, 2026-12-01) |
| VM Wazuh / OPNsense / Kali éteintes | **simulation uniquement** (sondes simulées) ; en réel, adresses non renseignées ⇒ « inconnu » |
| Exécution réelle via n8n, compte rendu signé | **non testé en réel** (exécuteur `dryrun` en production) |
| Redémarrage de Windows pendant une exécution | **non testé en réel** (couvert par simulation de redémarrage) |
