# Prochaines étapes

## Fait le 2026-11-30 (installation HP)

Installation, modèles, n8n, Telegram, sauvegardes, restauration isolée, tâches planifiées, démarrage
après redémarrage de Windows : voir `INSTALLATION_STATUS.md` § Installation HP.

## Immédiat

1. **Claude** (décision du propriétaire, reportée) : écrire soi-même `ANTHROPIC_API_KEY` dans `.env`,
   puis `scripts\stop.ps1; scripts\start.ps1` ; tester un appel bref, `/budget`, le plafond
   `AIORG_DAILY_BUDGET_USD` et le repli local. Intérêt principal : synthèse/arbitrage du Manager
   (le débat local à 3 dépasse 30 min sur ce poste).
2. **Vérification indépendante** : `ConsultationEngine.verify` existe mais n'est jamais appelée par le
   Manager (ni commande, ni test). Choisir le déclencheur (ex. confiance divergente, contradiction non
   arbitrée) et le brancher dans `Manager.run_mission`, avec test.
3. Adapter le périmètre lab : `config\local\policy.yaml` → `lab_scope` (réseaux réels du lab).
4. Conserver `N8N_ENCRYPTION_KEY` dans un gestionnaire de mots de passe (si ce n'est pas fait).
5. Mesurer un débat complet avec `max_seconds: 3600` (`config\local\limits.yaml`) et ajuster.

## Court terme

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
