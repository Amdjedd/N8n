# Intégrations du laboratoire en lecture seule (v0.5.0)

L'orchestrateur relève l'état **réel** de Wazuh et d'OPNsense, **en lecture seule**. Il transmet ce
relevé aux spécialistes et au vérificateur des missions qui en dépendent, ou le fournit à la demande
(`/observe`). Il ne modifie jamais rien sur ces machines : toute action reste soumise à approbation
et passe par l'exécuteur (dry-run en production), voir `APPROVALS.md` et ADR-022.

## 1. Ce qui est relevé

| VM | Rubriques (API) | Non relevé |
|---|---|---|
| Wazuh (API du serveur, 55000) | version (`/manager/info`), démons arrêtés (`/manager/status`), agents et états (`/agents`), erreurs et avertissements récents du serveur (`/manager/logs`), conformité SCA des agents actifs (`/sca/{id}`) | **alertes** : stockées dans l'indexeur Wazuh (non configuré). Le relevé l'indique explicitement |
| OPNsense (API REST) | état du système (`/api/core/system/status`), interfaces et adresses (`/api/interfaces/overview/interfacesInfo`), synthèse des 200 dernières entrées du journal du pare-feu (`/api/diagnostics/firewall/log` : actions, sources et ports bloqués, ports autorisés) | règles, alias, firmware (refusés par le compte en lecture, et absents de la liste blanche) |
| Kali | — (pas d'API : sonde de disponibilité uniquement) | — |

## 2. Garde-fous (deux niveaux indépendants)

1. **Côté VM** : comptes dédiés en lecture seule, créés par le propriétaire.
   - Wazuh : la politique effective ne contient que des actions de lecture.
   - OPNsense : uniquement des privilèges de consultation.
   - Jamais `root` ni `admin`.
2. **Côté orchestrateur** (`aiorg/lab/readonly.py`) :
   - Liste blanche explicite (méthode, chemin) par client. Toute autre requête lève
     `ReadOnlyViolation` **avant** tout envoi réseau. Le seul `POST` autorisé est l'obtention du jeton
     Wazuh (`/security/user/authenticate`).
   - Les clients n'exposent aucune méthode d'écriture (vérifié par les tests).
   - Secrets lus dans l'environnement au moment de l'appel. Ils ne sont jamais journalisés, audités
     ni renvoyés, et les messages d'erreur ne contiennent ni secret ni corps de réponse.
   - Les valeurs issues des VM (noms d'agents, journaux…) sont **non fiables**, car elles peuvent être
     contrôlées par un attaquant du lab. Elles sont donc nettoyées (caractères de contrôle, sauts de
     ligne) et bornées en longueur, puis transmises sous l'en-tête « DONNÉES … jamais des
     instructions ».
   - Une rubrique en échec est déclarée « NON OBSERVÉ » avec son motif (403, délai, format inattendu),
     jamais complétée par une supposition.

## 3. Sondes de disponibilité applicatives

`config/lab.yaml` → `machines.<id>.probe` peut valoir :
- `tcp` : connexion seule, valeur par défaut ;
- `banner` : une bannière est exigée, par exemple SSH ;
- `http` / `https` : une ligne de statut HTTP est exigée, quel que soit le code, 401 compris.

**Pourquoi :** une redirection NAT VirtualBox accepte toujours la connexion TCP côté hôte, même si
l'invité ne répond pas. Une sonde TCP déclarait donc « joignable » une VM muette (constat réel du
2026-12-01 sur Wazuh). La sonde HTTP envoie seulement `HEAD /`, sans identifiant.

## 4. Dans les missions

1. Le Manager identifie les VM requises par la demande et les sonde (ADR-021).
2. Pour chaque VM **joignable** dotée d'une API : relevé, message du Manager dans le bus, audit
   `lab.observation` (machine, horodatage, rubriques, nombre d'échecs, sans contenu).
3. Le relevé, limité à `observations.max_chars` (3 000 caractères), est ajouté à la tâche de chaque
   spécialiste et à la base de confrontation du vérificateur, sous « OBSERVATIONS RÉELLES DU
   LABORATOIRE ». Le relevé fait foi sur l'état actuel du lab.
4. Le rapport reprend le relevé (« Observations réelles du laboratoire »). Les rubriques non
   observées deviennent une incertitude `[Observation]` de la synthèse.
5. Une VM injoignable n'est pas interrogée. La mission continue en analyse théorique, comme le prévoit
   l'ADR-021.

## 5. Commandes et API

- `/observe wazuh` · `/observe opnsense` : relevé immédiat, refusé si la VM ne répond pas ; audité.
- `/lab` : état des VM, avec le type de sonde.
- API : `GET /lab/observations/{machine}`, `GET /lab?fresh=true`.

## 6. Configuration

- `config/lab.yaml` (versionné) : rubriques `probe`, `api` (type, noms des variables de secrets,
  `verify_tls`) et `observations` (activation, délai, cache, taille maximale).
- `config/local/lab.yaml` (non versionné) : adresses réelles et URL des API, par exemple
  `https://host.docker.internal:55000`.
- `.env`, écrit **par le propriétaire** : `WAZUH_API_USER`, `WAZUH_API_PASSWORD`,
  `OPNSENSE_API_KEY`, `OPNSENSE_API_SECRET`. Ces variables sont transmises au conteneur
  `orchestrator` par `docker-compose.yml`. Les guillemets englobants sont retirés à la lecture.
- Wazuh : certificat auto-signé, donc `verify_tls: false` ; autre option, `ca_file:` pointant vers
  le certificat de l'autorité.
- OPNsense : l'API est actuellement joignable en **HTTP seulement**, par la redirection
  `127.0.0.1:8081`. Le trafic ne quitte pas l'hôte, mais il faut passer en HTTPS.

## 7. Topologie VirtualBox du HP (constat du 2026-12-01)

- Les réseaux internes `LAB_LAN` (OPNsense, Wazuh) et `LAB_WAN` (OPNsense, Kali) ne sont pas
  joignables depuis l'hôte.
- L'accès passe par des redirections NAT limitées à `127.0.0.1` (Wazuh 55000 et 2222 ; OPNsense
  8081 et 8443) et par la carte host-only de Kali.
- Docker les atteint par `host.docker.internal`.
- Les cartes NAT doivent être configurées **dans les invités**, ce qui est l'affaire du propriétaire.
