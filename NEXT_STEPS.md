# Prochaines étapes

## Fait le 2026-11-30 (installation HP)

Installation, modèles, n8n, Telegram, sauvegardes, restauration isolée, tâches planifiées, démarrage
après redémarrage de Windows : voir `INSTALLATION_STATUS.md` § Installation HP.

## Fait le 2026-11-30 (v0.3.0)

Vérification indépendante intégrée au cycle du Manager (ADR-018, `documentation/VERIFICATION.md`) ;
console graphique du workflow global `http://127.0.0.1:8800/ui` (ADR-019, `documentation/WORKFLOW.md`).

## Fait le 2026-12-01 (v0.5.0)

Relevés réels en lecture seule (Wazuh, OPNsense) transmis aux missions, sondes applicatives,
`/observe` (ADR-022, `documentation/LAB.md`) ; OPNsense validé en réel (mission M406f8690b381).

## Fait le 2026-12-01 (v0.4.0)

Cycle d'approbation durable (ADR-020) et détection des VM du laboratoire (ADR-021) ; mission
M7d7bce9b0f97 débloquée ; approbation et refus réels validés depuis Telegram.

## Immédiat

1. **Wazuh muet depuis 19 h 50** (API et SSH ne répondent plus par la redirection NAT ; la VM tourne) :
   vérifier dans la VM que la carte NAT garde son adresse (configuration persistante, netplan).
   Puis `/lab` (doit passer à `up`), `/observe wazuh`, une mission dépendante : seule étape manquante
   pour valider en réel le client Wazuh (v0.5.0).
2. Lab : OPNsense en HTTPS ; alertes Wazuh via l'indexeur (compte en lecture dédié) ; rendre
   bloquant le contrôle anti-secrets de `scripts\sync.ps1` (comparaison avec les valeurs de `.env`).
3. **Compléter le référentiel validé** avec les faits propres au lab (plages IP, VLAN, versions,
   ports des autres services) : `/reference <fait sourcé>`. *(Fait Wazuh inscrit le 2026-12-01 ;
   mission test relancée 3 fois, voir `INSTALLATION_STATUS.md` v0.3.2.)*
4. **Claude** (décision du propriétaire, reportée) : écrire soi-même `ANTHROPIC_API_KEY` dans `.env`,
   puis `scripts\stop.ps1; scripts\start.ps1` ; tester un appel bref, `/budget`, le plafond
   `AIORG_DAILY_BUDGET_USD` et le repli local. Usages : synthèse du Manager, modèle de comparaison
   du vérificateur (profil `verification`).
5. Ouvrir la console (`scripts\ui.ps1 -CopyToken`) sur une vraie mission ; après la prochaine
   sauvegarde et le prochain test de restauration planifiés, les blocs correspondants doivent passer
   de « inconnu » à « actif ».
6. Adapter le périmètre lab : `config\local\policy.yaml` → `lab_scope` (réseaux réels du lab).
7. Conserver `N8N_ENCRYPTION_KEY` dans un gestionnaire de mots de passe (si ce n'est pas fait).
8. Mesurer un débat complet (désormais avec vérification) avec `max_seconds: 3600` et ajuster.

## Court terme

- Vérification : références inventées non précises (« RFC 791 ») encore non signalées ; commande `/verify <mission>`
  (vérification à la demande) ; mesurer le taux de détection sur un jeu d'erreurs connues.
- Console : état d'activation des workflows via l'API n8n (clé API n8n à créer par le propriétaire) ;
  flux temps réel (SSE) au lieu de l'interrogation.

- Tester le serveur MCP depuis Claude Code sur le HP (`claude mcp add aiorg -- docker exec -i aiorg-orchestrator-1 python -m aiorg mcp`).
- Tester une restauration en production sur une archive récente (après sauvegarde `pre-restore`).
- Brancher une première action réelle dans le workflow exécuteur (ex. SSH en lecture
  seule vers une VM de lab), puis `AIORG_EXECUTOR=n8n`.
- Configurer l'intégration Wazuh → `http://<hp>:5678/webhook/aiorg-wazuh-alert`
  (en-tête `X-Aiorg-Token`) — voir `documentation/N8N.md`.
- Activer les spécialistes utiles : `/activate soc-siem-expert`, `/activate ad-security-expert`…
- Renseigner `AIORG_BACKUP_SECONDARY` (disque externe ou NAS) dans `.env`.
- Supprimer la branche `backup/pre-identity-rewrite-20261129` quand la réécriture est validée (décision du propriétaire).

## Optionnel

- Migrer vers un dépôt dédié `ai-agent-infrastructure` :
  ```powershell
  # après création du dépôt vide sur GitHub
  git remote add aiinfra https://github.com/Amdjedd/ai-agent-infrastructure.git
  git push aiinfra claude/ai-agent-infrastructure-f4k8j8:main
  ```
  puis utiliser `install.ps1 -RepoUrl <nouvelle URL> -Branch main`.
- Fusionner la branche dans `main` sur `Amdjedd/N8n` (pull request).

## Blocages connus

| Blocage | Cause | Action |
|---|---|---|
| Dépôt nommé `N8n` et non `ai-agent-infrastructure` | création de dépôt hors périmètre de la session cloud | migration optionnelle ci-dessus |
| Test Claude réel | `ANTHROPIC_API_KEY` non renseignée (choix du propriétaire) | voir Immédiat §1 |
| Missions locales lentes | ~2 min par appel modèle sur ce poste (CPU + iGPU partagé) | Claude pour le Manager, ou débats à 2 spécialistes |
