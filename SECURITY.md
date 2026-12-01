# Sécurité

## 1. Périmètre et hypothèses

Système mono-propriétaire sur un poste Windows 11. Actifs : secrets (jetons
Telegram/Anthropic, mots de passe PostgreSQL, clé n8n, HMAC), mémoire (peut
contenir des données de lab/SOC), capacité d'action (via n8n), budget cloud.

## 2. Modèle de menace (STRIDE résumé)

| Menace | Vecteur | Contrôle |
|---|---|---|
| Usurpation du propriétaire | messages Telegram d'un tiers | liste blanche `TELEGRAM_ALLOWED_USER_IDS`, chats privés uniquement, rejets audités ; bouton d'approbation vérifié côté serveur (identité + code + empreinte de l'action) |
| Approbation détournée (v0.4.0) | bouton ancien ou falsifié, doublon, réponse tardive, action modifiée après présentation | empreinte SHA-256 de l'action revérifiée à la décision et avant exécution ; décision conditionnelle `pending → …` ; expiration ; réservation atomique de l'exécution ; agent jamais approbateur ; tout refus audité — `documentation/APPROVALS.md` |
| Action appliquée sur une VM éteinte ou inconnue | supposition d'état | sonde TCP en lecture seule avant exécution ; indisponible ⇒ `blocked`, jamais « validé en réel » ; aucune VM démarrée automatiquement |
| Compromission du compte Telegram | vol de session | 2FA Telegram recommandée ; codes de confirmation pour risques élevés ; arrêt d'urgence ; actions par défaut en `dryrun` |
| Injection de prompt (logs, documents, alertes Wazuh, relevés du lab, sorties d'agents) | contenu malveillant transmis aux modèles (ex. nom d'agent Wazuh ou entrée de journal forgés depuis le lab) | consignes « données ≠ instructions » dans chaque prompt ; valeurs des relevés nettoyées et bornées (une ligne, longueur maximale) ; **aucun pouvoir direct** des modèles : toute action passe par la passerelle (politique déterministe, non-IA) ; permissions non modifiables par un agent ; refus hors périmètre lab non approuvable |
| Élévation de privilèges d'un agent | agent ou fiche LLM demandant des permissions | permissions élevées filtrées à la création et au seed ; `set_permissions` réservé à `owner` ; aucune route MCP/agent pour approuver ou octroyer |
| Altération de la traçabilité | modification de la base | journal d'audit à chaînage SHA-256 (`audit-verify`), copie JSONL, verrou consultatif PostgreSQL |
| Fuite de secrets | Git, journaux, rapports | `.gitignore` strict, `.env` hors dépôt avec ACL restreinte, masquage récursif (clés `*token*`, `*secret*`, motifs `sk-ant-`, jetons Telegram/GitHub/AWS) avant audit ; test automatique anti-secrets |
| Exposition réseau | ports publiés | tous les ports sur `127.0.0.1` ; Telegram en sortant ; Ollama sur loopback ; webhook optionnel derrière Cloudflare Tunnel |
| Rejeu / falsification d'ordres d'exécution | appel direct du webhook n8n | HMAC-SHA256 + horodatage ±300 s, comparaison à temps constant ; callbacks signés et refusés si la demande n'est pas approuvée |
| Déni de service économique | boucles de débat, appels excessifs | limites par mission (tours, messages, appels, tokens, coût, durée), plafond journalier, circuit breaker |
| Tests offensifs hors autorisation | cible externe proposée par un agent | `lab_scope` explicite ; détection d'outils offensifs dans les commandes ; refus non approuvable |
| Vérificateur détourné (injection dans les affirmations vérifiées) | contenu d'agent ou de journal visant le vérificateur | agent d'analyse uniquement : `memory.read` seul, **aucune permission élevée possible même pour le propriétaire** (`ANALYSIS_ONLY`, audité), ni consultation d'agents ni proposition d'action, sortie jamais transmise à la passerelle, aucun acteur `owner` ; garde-fous déterministes sur ses verdicts |
| Console de supervision (`/ui`) | XSS via contenus de modèles, vol du jeton | lecture seule ; CSP stricte sans script en ligne ni CDN ; rendu `textContent` uniquement ; jeton Bearer en `sessionStorage` de l'onglet ; port `127.0.0.1` |

## 3. Secrets

- Stockés **uniquement** dans `.env` (généré par `install.ps1`, valeurs aléatoires
  48 hex), ACL : utilisateur courant, SYSTEM, Administrateurs.
- Jamais saisis dans un chat (y compris avec Claude Code) : saisie masquée
  (`Read-Host -AsSecureString`) ou édition directe du fichier par le propriétaire.
- Identifiants des systèmes cibles capables de **modifier** (SSH lab, API en écriture) : **coffre de
  n8n** (chiffré par `N8N_ENCRYPTION_KEY`), jamais dans l'orchestrateur.
- Exception (ADR-022) : comptes API Wazuh et OPNsense **en lecture seule** dans `.env`
  (`WAZUH_API_*`, `OPNSENSE_API_*`), écrits par le propriétaire, utilisés par l'orchestrateur pour
  les relevés ; double verrou : droits de lecture côté VM + liste blanche côté client
  (`documentation/LAB.md`). Jamais de compte root/admin.
- Rotation : modifier la valeur dans `.env`, puis `scripts\stop.ps1; scripts\start.ps1`
  (pour les mots de passe PostgreSQL : `ALTER ROLE` dans la base avant redémarrage).
- Sauvegardes : `.env` exclu par défaut ; `-IncludeSecrets` ⇒ stocker l'archive chiffrée.

## 4. Arrêt d'urgence

`/killswitch` (Telegram), `POST /killswitch`, `python -m aiorg killswitch on`,
`scripts\stop.ps1 -Emergency`. Effets : nouvelles missions refusées, missions en
cours stoppées avant le prochain appel ou message, exécutions bloquées même
pour une demande déjà approuvée. Reprise : `/resume`.

## 5. Durcissement des conteneurs

Orchestrateur : utilisateur non-root (UID 10001), système de fichiers en lecture
seule (`read_only`, `/tmp` en tmpfs), `no-new-privileges`, `cap_drop: ALL`,
configuration montée en lecture seule. PostgreSQL : rôles distincts par base,
`REVOKE ALL … FROM PUBLIC`, port non publié. n8n : diagnostics désactivés,
`N8N_BLOCK_ENV_ACCESS_IN_NODE=false` (nécessaire aux workflows signés —
**ne pas importer de workflows non revus**).

## 6. Risques résiduels connus

- Le compte Telegram est l'unique facteur d'authentification du canal mobile.
- n8n peut lire les variables d'environnement depuis un nœud Code : un workflow
  malveillant importé pourrait lire le secret HMAC. Mitigation : revue des workflows.
- Les modèles peuvent produire des analyses erronées : la vérification indépendante
  (ADR-018) en détecte une partie et le rapport signale verdicts, confiances et
  incertitudes ; le vérificateur peut lui-même se tromper ; la décision reste humaine.
- PSScriptAnalyzer n'a pas pu être exécuté dans l'environnement cloud
  (PSGallery inaccessible) ; la syntaxe a été validée par le parseur PowerShell.

## 7. Signalement

Projet personnel : consigner tout incident dans `NEXT_STEPS.md` et vérifier
l'intégrité avec `python -m aiorg audit-verify`.
