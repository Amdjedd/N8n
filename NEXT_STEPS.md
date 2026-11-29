# Prochaines étapes

## Immédiat (à la reconnexion du HP)

0. Relier le HP à la session Claude : créer `C:\AI-Infrastructure`, puis Claude Desktop → Paramètres →
   Claude Code → Remote Control → ajouter ce dossier ; ou lancer Claude Code directement sur le HP.
   Note : l'historique GitHub a été réécrit (ADR-015) — un ancien clone doit être réaligné (CLAUDE.md §3).

1. Dire à Claude Code sur le HP : « MON HP EST CONNECTÉ. RÉCUPÈRE LE PROJET GITHUB ET INSTALLE MON INFRASTRUCTURE. »
   (procédure dans `CLAUDE.md`).
2. Renseigner soi-même dans `C:\AI-Infrastructure\.env` : `TELEGRAM_BOT_TOKEN`,
   `TELEGRAM_ALLOWED_USER_IDS`, (optionnel) `ANTHROPIC_API_KEY`.
3. Valider la liste de modèles à télécharger (`documentation/MODELS.md`) —
   minimum conseillé : `qwen3:8b` + `nomic-embed-text`.
4. Créer le compte propriétaire n8n (http://localhost:5678).
5. Adapter le périmètre lab : copier `config/policy.yaml` vers
   `config/local/policy.yaml` et modifier `lab_scope` (réseaux réels du lab).
6. Tester depuis Telegram : `/health`, `/agents`, `Consulte l'expert réseau : …`,
   `Fais débattre trois spécialistes sur …`, une approbation.

## Court terme

- Calibrer `config/limits.yaml` (durées CPU réelles, `max_seconds`).
- Brancher une première action réelle dans le workflow exécuteur (ex. SSH en lecture
  seule vers une VM de lab), puis `AIORG_EXECUTOR=n8n`.
- Configurer l'intégration Wazuh → `http://<hp>:5678/webhook/aiorg-wazuh-alert`
  (en-tête `X-Aiorg-Token`) — voir `documentation/N8N.md`.
- Activer les spécialistes utiles : `/activate soc-siem-expert`, `/activate ad-security-expert`…
- Renseigner `AIORG_BACKUP_SECONDARY` (disque externe ou NAS) dans `.env`.
- Conserver `N8N_ENCRYPTION_KEY` dans un gestionnaire de mots de passe (restauration hors de ce compte Windows).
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
| Tests Ollama/Claude/Telegram réels | aucun service ni secret dans le cloud | à exécuter sur le HP (`diagnose.ps1 -SelfTest`) |
