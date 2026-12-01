# Vérification indépendante

> Décision : ADR-018 · Code : `orchestrator/aiorg/manager/verification.py`,
> `ConsultationEngine.verify` / `request_corrections`, `Manager.verify_and_correct` /
> `apply_verification_guard` · Agent : `agents/verification/verifier.yaml` · Tests :
> `orchestrator/tests/test_verification.py`.

## 1. Place dans le cycle d'une mission

```
plan → consultation (tour 0) → questions inter-agents → débat (si besoin)
     → 5. VÉRIFICATION INDÉPENDANTE ───────────────┐
           tour 1 : affirmations de tous les auteurs │ verdicts, contradictions,
           corrections demandées aux auteurs        │ hypothèses, manques
           tour 2 : revérification des auteurs corrigés
     → 6. SYNTHÈSE du Manager  ◄── rapport de vérification (entrée OBLIGATOIRE)
           + prise de position sur chaque affirmation non vérifiée
           + garde-fou déterministe (le rapport ne peut pas être ignoré)
     → 7. seconde consultation (si information manquante décisive)
     → 8. actions → approbation humaine → 9. rapport + notification
```

La vérification intervient **après** les réponses des agents et **avant** la synthèse : le
vérificateur ne voit jamais les conclusions du Manager, qui n'existent pas encore.

## 2. Indépendance du vérificateur

| Mesure | Effet | Où |
|---|---|---|
| Agent système distinct `verifier` (rôle, prompt, profil `verification`) | ne reprend pas le raisonnement du Manager ni des spécialistes | `agents/verification/verifier.yaml` |
| Jamais planifié ni consultable (`SYSTEM_AGENTS`) | ne participe ni aux débats ni aux questions | `registry.specialists()` |
| Contexte isolé : demande + affirmations atomiques | ni plan, ni synthèse, ni scores de confiance, ni historique | `VerificationEngine.build_prompt` |
| Auteurs anonymisés (« Analyste A, B… », identifiants et noms masqués dans le texte) | pas de biais d'autorité | `VerificationEngine.scrubber` |
| Référentiel = mémoire collective **validée** uniquement | un rapport non validé (ex. erreur passée) ne sert jamais de preuve | `VerificationEngine.knowledge` |
| Protocole contradictoire par affirmation, preuve exigée | pas de « tout est correct » global | `VERIFIER_PROTOCOL` |
| Diversité de modèle configurable | modèle différent des auteurs si disponible | `verification.model_diversity`, profil `verification` |

**Mise à jour (2026-12-01) : diversité atteinte.** `gemma3:12b` (famille Gemma) vérifie les
affirmations des spécialistes Qwen3, et l'arbitre aveugle (qwen3:30b-a3b) est un autre modèle que le
vérificateur (`model_diversity: prefer`). Choix fondé sur un banc à vérité connue
(`documentation/MODELS.md`) : 9,5/10 et aucune fausse accusation, contre une fausse accusation dans
2 essais sur 3 pour qwen3:30b-a3b.

**Historique (2026-11-30).** Les modèles locaux installés étaient de la même famille (Qwen3) :
le vérificateur utilise `qwen3:30b-a3b`, comme les spécialistes. L'indépendance repose donc sur le
contexte, l'anonymisation, le protocole et les garde-fous, pas sur un modèle différent. Le rapport
l'indique (« même modèle que les auteurs : oui »). Pour une diversité réelle : un modèle d'une autre
famille (décision du propriétaire, voir `NEXT_STEPS.md`) ou Claude comme modèle de comparaison
(profil `verification` dans `config/local/models.yaml`, puis `model_diversity: prefer`).

## 3. Ce que vérifie le vérificateur

Pour chaque affirmation (conclusion ou constat d'un spécialiste, `C1`, `C2`…) :

| Statut | Signification | Exigence |
|---|---|---|
| `verified` | vérifiée | preuve concrète (RFC, NIST, ATT&CK, documentation éditeur…) |
| `contested` | douteuse, partiellement fausse, contredite | motif |
| `incorrect` | fausse | information exacte dans `correction` |
| `unverifiable` | dépend de l'environnement du propriétaire ou d'informations absentes | manques listés |

Plus : nature (`fact`, `assumption`, `recommendation`), contradictions entre affirmations,
hypothèses présentées comme des faits, informations manquantes, demandes de correction.

## 4. Garde-fous déterministes (hors modèle)

- « vérifiée » sans preuve explicite (< 20 caractères) ⇒ **non vérifiable** ;
- affirmation non examinée par le vérificateur ⇒ **non vérifiable** ;
- « incorrecte » sans correction fournie ⇒ **contestée** ;
- toute affirmation incorrecte ou contestée ⇒ **demande de correction** à son auteur (politique du
  Manager, même si le vérificateur ne l'a pas demandée) ;
- identifiants inconnus ou dupliqués ignorés (tracés dans `guards`) ;
- référence précise (section, contrôle, révision, CVE, version) citée comme preuve et absente du
  référentiel validé ⇒ note « citée de mémoire par le modèle, non vérifiée » (le verdict est
  conservé mais signalé : les modèles locaux n'ont aucun accès documentaire) ;
- sortie tronquée (limite de tokens) ⇒ verdicts complets récupérés, troncature signalée, le reste
  « non examiné » ;
- **affirmation exclusive contredite par le référentiel** (v0.3.2) : « uniquement / seulement /
  seul… » + un port que le référentiel validé associe, dans la même proposition, à d'autres ports
  qu'elle omet ⇒ jamais « vérifiée » : **contestée**, correction indiquant les ports omis
  (ex. « uniquement TCP 1515 » face à « événements sur 1514/tcp, enregistrement sur 1515/tcp ») ;
- **dérive de correction** (v0.3.2) : un port présent avant la correction, absent après, que la
  demande ne visait pas ⇒ signalé au Manager (« régression possible »), ajouté aux incertitudes,
  confiance ≤ 0,75, mentionné dans le rapport.

## 4 bis. Arbitrage aveugle des objections (`blind_arbitration`)

Constat réel (mission M6957e920cf77) : un spécialiste avait **raison** (1515/tcp pour
l'enregistrement Wazuh) ; le vérificateur l'a jugé « incorrect » à tort ; l'auteur a cédé ; la
revérification a validé la version fausse. Une vérification peut donc *imposer* une erreur.

Depuis : chaque verdict « incorrecte » est soumis, **avant toute demande de correction**, à un second
appel indépendant qui reçoit l'affirmation d'origine et la correction proposée comme « version A /
version B » dans un ordre aléatoire, sans savoir laquelle vient du vérificateur :

| Arbitrage | Effet |
|---|---|
| la correction est exacte | verdict « incorrecte » confirmé → correction demandée à l'auteur |
| la version d'origine est exacte, ou les deux | « contestée », note « objection NON confirmée », **aucune correction imposée** |
| aucune / indéterminé | « contestée », clarification demandée |

Côté auteur, la demande de correction précise que le vérificateur peut se tromper : l'auteur corrige
seulement s'il confirme l'objection, sinon il maintient sa position et la réfute (`rebuttal`).
Côté Manager, toute position modifiée après objection supprime le raccourci « single » : le Manager
voit la version d'origine, l'objection, l'arbitrage, la version révisée et la réfutation, et doit
arbitrer explicitement.

## 4 ter. Erreurs introduites APRÈS la vérification (`final_check`)

Constat réel (mission M7cc0071c546d) : la vérification avait validé « enregistrement sur 1515/tcp » ;
une **seconde consultation** (non revérifiée) a affirmé « 1515 réservé à l'API », et la synthèse
finale a conclu « autoriser uniquement 1514 » (confiance 0,95). Désormais :

1. les réponses de seconde consultation passent par un **tour de vérification** (avec arbitrage
   aveugle) avant la nouvelle synthèse ;
2. **contrôle de cohérence de la synthèse** : résumé, constats consolidés et recommandations du
   Manager sont vérifiés comme affirmations anonymes (« Synthèse »), confrontés aux constats établis
   pendant la mission (fournis comme référence « à confronter, pas à recopier ») ; arbitrage aveugle
   des verdicts « incorrecte ». Rien n'est réécrit en silence : chaque conclusion incorrecte ou
   contestée devient une incertitude « [Contrôle final] », plafonne la confiance (0,6 / 0,75) et
   rend le verdict « négatif » ; section dédiée dans le rapport.

## 5. Verdict

| Verdict | Condition |
|---|---|
| `conforme` | toutes les affirmations vérifiées, aucune contradiction, aucun manque |
| `réserves` | affirmation contestée, fait non vérifiable ou information manquante |
| `négatif` | au moins une affirmation incorrecte ou une contradiction |
| `non vérifié` | vérification en échec, expirée, désactivée ou interrompue |

## 6. Ce que fait le Manager du rapport

1. **Corrections** : renvoie les objections aux auteurs (`correction_request`, ≤ `max_corrections`
   auteurs) ; chaque auteur corrige ou maintient avec preuve (`correction`) ;
2. **Revérification** (un tour) des seuls auteurs corrigés ;
3. **Synthèse** : le rapport est inséré dans le prompt ; le Manager doit remplir
   `verification_disposition` pour chaque affirmation non vérifiée :
   `accepted` (verdict retenu), `corrected`, `rejected` (maintenue contre l'avis du vérificateur,
   justification obligatoire), `uncertain` ;
4. **Seconde consultation** possible si une information manquante est décisive ;
5. **Garde-fou** (`apply_verification_guard`) : affirmation incorrecte/contestée non traitée ⇒
   ajoutée aux incertitudes ; désaccord Manager/vérificateur ⇒ affiché dans les contradictions ;
   incorrecte non résolue ⇒ confiance ≤ 0,6 ; vérification en échec/expirée ⇒ confiance ≤ 0,7 et
   mention « conclusions NON vérifiées ».

Le rapport de mission contient une section **« 4. Vérification indépendante »** rendue depuis le
rapport du vérificateur lui-même (jamais réécrite par le Manager), avec la décision du Manager.

## 7. Sécurité et permissions

- Permissions du vérificateur : `memory.read` uniquement. Le registre **refuse toute permission
  élevée**, même demandée par le propriétaire (`ANALYSIS_ONLY`), et l'audite
  (`agent.permissions.forbidden`).
- Pas de `agents.consult` ni `actions.propose` ; son schéma de sortie ne contient aucune action ;
  sa sortie n'est jamais transmise à la passerelle d'approbation.
- Il n'a pas d'acteur `owner` : il ne peut rien approuver (`ApprovalService` l'impose).
- Agent système : ni supprimable ni désactivable par le registre ; la vérification se désactive
  uniquement par configuration (`verification.enabled`), ce que le rapport signale.

## 8. Traçabilité

| Trace | Contenu |
|---|---|
| Message `verify` (manager → verifier) | affirmations, étiquettes d'anonymisation, tour |
| Message `verification` (verifier → manager) | rapport complet du tour (verdicts, preuves, garde-fous, modèle) |
| Message `decision` | corrections demandées ; prise de position du Manager |
| Messages `correction_request` / `correction` | objection transmise, réponse de l'auteur (`in_reply_to`) |
| Audit `verification.completed` | statut, verdict, modèle, compteurs, corrections (chaîne SHA-256) |
| `missions.result.verification` | rapport consolidé (tours, affirmations finales, corrections) |
| Événements internes | `verification.started`, `verification.corrections`, `verification.completed` |

## 9. Configuration (`config/limits.yaml` → `verification`)

| Clé | Défaut | Rôle |
|---|---|---|
| `enabled` | `true` | active la vérification |
| `modes` | `[single, consult, debate]` | modes de mission vérifiés |
| `timeout_s` | `1200` | au-delà : « expirée » (résultat tardif ignoré) |
| `num_ctx` | `16384` | contexte Ollama du vérificateur (réflexion qwen3 + rapport) |
| `max_claims` | `24` | affirmations par tour |
| `max_corrections` | `3` | auteurs sollicités |
| `reverify_after_correction` | `true` | tour de revérification |
| `blind_arbitration` | `true` | arbitrage aveugle des verdicts « incorrecte » avant correction |
| `final_check` | `true` | revérification des secondes consultations + contrôle de cohérence de la synthèse |
| `reference_items` | `4` | connaissances validées fournies |
| `anonymize_authors` | `true` | anonymisation |
| `model_diversity` | `prefer` | vérificateur ≠ modèle des auteurs, arbitre ≠ modèle du vérificateur (si installé) |

Profil modèle : `config/models.yaml` → `profiles.verification`.

## 10. Coût et limites

- +1 appel modèle par mission (vérification), +1 par auteur corrigé, +1 de revérification : sur le
  HP, compter quelques minutes supplémentaires par mission (mesures : `documentation/MODELS.md`).
- Le vérificateur reste un modèle de langage : il peut se tromper ou ignorer une erreur. Les
  garde-fous empêchent la validation sans preuve, pas l'erreur du vérificateur lui-même.
- Coût du contrôle final : +1 appel du vérificateur (~2 min avec gemma3:12b), +1 par seconde
  consultation.
- Constat réel : les auteurs tendent à adopter l'objection du vérificateur sans contre-examen
  (complaisance du modèle) ; une objection elle-même excessive peut donc se propager. La décision
  du Manager et la vôtre restent nécessaires.

## 10 bis. Ce que la vérification ne peut pas garantir (constat du 2026-12-01)

Sur 6 missions réelles de la même demande (ports Wazuh, prémisse fausse 12200/tcp), la réponse
finale a été juste 2 fois et fausse 4 fois (dont 1 synthèse de repli). Chaque couche
(spécialiste, vérificateur qwen3 ou gemma3, arbitre, Manager) s'est trompée au moins une fois sur le
même fait (1515/tcp = enregistrement), et une vérification erronée a parfois entraîné l'auteur dans
l'erreur. **Plusieurs modèles faillibles qui se contrôlent ne produisent pas de vérité.** Ce que la
vérification apporte de façon fiable : la traçabilité, la détection d'une partie des erreurs, la
signalisation des désaccords (verdict « négatif », incertitudes, confiance plafonnée) — la décision
reste humaine.

**Remède : le référentiel validé.** Les faits établis par le propriétaire (`/reference <fait>`) sont
fournis au vérificateur comme seule source de vérité, avant toute connaissance des modèles. Les
faits récurrents du lab (ports, adresses, versions, règles) doivent y être inscrits.

**Avec le référentiel renseigné** (fait Wazuh inscrit par `/reference`, retrouvé avec un score de
0,856) : le vérificateur cite bien le référentiel, mais un modèle ne l'applique pas toujours
(« uniquement TCP 1515 » vérifié alors que sa propre preuve cite 1514). D'où les deux garde-fous
déterministes de v0.3.2 (§4) : ils ne dépendent pas du jugement du modèle.

| Mission | Configuration | Réponse finale |
|---|---|---|
| M7d7bce9b0f97 | référentiel, sans garde-fous | ❌ « uniquement TCP 1515 » (1514 retiré par une correction portant sur l'ICMP) |
| Mc4a5b2b16a9c | + exclusivité et dérive | ⚠ « uniquement 1514 » détecté et corrigé, mais 55000 ajouté (défaut de découpage, corrigé) |
| Mcddee5d0137c | + correctif de découpage | ✅ 1514 + 1515, 12200 rejeté, SSH ≠ TLS |

Le succès de Mcddee5d0137c vient d'un spécialiste juste dès le départ : les garde-fous n'y ont pas
été sollicités. Leur efficacité réelle est établie par Mc4a5b2b16a9c (exclusivité détectée deux
fois, correction obtenue) et par les tests. Des références inventées subsistent (« RFC 791 »,
« [propriétaire], 2023 ») : elles sont signalées quand elles sont précises, pas toujours sinon.

## 11. Résultats réels (HP, 2026-11-30)

- Mission M505ff9bb39b4 : attribution erronée d'une exigence « VLAN » aux normes CIS/NIST détectée
  (2 incorrectes, 2 contestées sur 8), corrections obtenues des 2 auteurs ; revérification tronquée
  (budget corrigé depuis).
- Sonde de détection : 5/5 verdicts justes, dont l'erreur réelle du 8b (ports 12200-12202) et
  « SSH en TLS 1.3 », contradiction entre analystes détectée.
- Mission M6957e920cf77 : le vérificateur a « corrigé » à tort 1515/tcp, l'auteur a cédé → origine
  de l'arbitrage aveugle (§4 bis).
- Mission Mbedb6c7e9134 (même demande, après correctifs) : même erreur du vérificateur, rejetée 2/2
  par l'arbitrage aveugle ; réponse finale juste, arbitrage explicite du Manager.
- Détails et durées : `INSTALLATION_STATUS.md` et `documentation/MODELS.md`.
