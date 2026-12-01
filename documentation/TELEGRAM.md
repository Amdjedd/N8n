# Interface Telegram

## 1. Création du bot

1. Dans Telegram, ouvrir **@BotFather** → `/newbot` → nom et identifiant (`..._bot`).
2. Copier le jeton fourni dans `.env` : `TELEGRAM_BOT_TOKEN=...` (jamais dans un chat).
3. Obtenir votre identifiant numérique via **@userinfobot** → `TELEGRAM_ALLOWED_USER_IDS=123456789`.
4. Recommandé : BotFather → `/setjoingroups` → **Disable** (le bot ne sert qu'en privé).
5. Activer la **validation en deux étapes** de votre compte Telegram.
6. `scripts\stop.ps1; scripts\start.ps1`, puis envoyer `/start` au bot.

## 2. Sécurité du canal

- Seuls les identifiants listés sont servis, **en conversation privée** ; tout autre
  message est ignoré et journalisé (`telegram.unauthorized`).
- Mode **polling** (défaut) : uniquement des connexions HTTPS **sortantes** vers
  `api.telegram.org` ; aucun port entrant.
- Boutons d'approbation : l'identité de l'émetteur et le code de confirmation sont
  revérifiés côté serveur ; un bouton transféré ou cliqué par un tiers est sans effet.
- Le jeton du bot n'apparaît jamais dans les journaux (URL non journalisée, masquage).

## 3. Commandes

| Formulation naturelle | Commande équivalente |
|---|---|
| « Lance une analyse de sécurité de … » | `/mission <demande> [--local]` |
| « Consulte l'expert réseau : … » | `/consult réseau <question>` |
| « Fais débattre trois spécialistes sur … » | `/debate 3 <sujet>` · `/debate cyber-expert,network-expert <sujet>` |
| « Crée un nouvel expert Python » | `/create <description>` |
| « Montre-moi les agents disponibles » | `/agents` · `/agent <id>` · `/catalog` · `/activate <id>` |
| « Quel est l'état des projets ? » | `/status` · `/show <id>` · `/report <id>` |
| « Arrête la mission » | `/stop [id]` |
| « Approuve cette action » | `/approve [id] [code]` · bouton ✅ · `/reject [id]` · `/pending` · `/retry <id>` (exécution bloquée) · `/testapproval` (test contrôlé sans effet) |
| — | `/lab` (état des VM du laboratoire, sonde en lecture seule) · `/rerun <mission> [analyse]` |
| « Que dit Wazuh ? », « État d'OPNsense » | `/observe wazuh` · `/observe opnsense` (relevé réel en lecture seule) |
| « Arrêt d'urgence » | `/killswitch` · `/resume` |
| — | `/edit <id> <champ> <valeur>` · `/enable` · `/disable` · `/delete <id> confirmer` |
| — | `/grant <id> <permission> confirmer` · `/revoke <id> <permission>` |
| — | `/budget` · `/memory <requête>` · `/validate <mission>` · `/reference [fait]` (référentiel validé du vérificateur) · `/health` |

`--local` (ou `#local`) : mission sans aucun modèle cloud (données sensibles).

## 4. Notifications reçues

Demandes d'approbation (avec boutons), fin de mission (synthèse + `/report`),
échecs, résultats d'actions exécutées par n8n, briefing quotidien et alertes de
surveillance (workflows n8n via `/notify`).

## 5. Mode webhook HTTPS (optionnel)

Utile uniquement pour une latence minimale. Exige une URL publique HTTPS :

1. Cloudflare Zero Trust → Networks → Tunnels → créer un tunnel, copier le jeton
   dans `CLOUDFLARE_TUNNEL_TOKEN`.
2. Hostname public (ex. `bot.example.com`) → service `http://orchestrator:8800`.
3. **Restreindre l'exposition au seul chemin `/telegram/webhook`** (règle WAF ou
   Access) : le reste de l'API ne doit pas être public.
4. `.env` : `TELEGRAM_MODE=webhook`, `TELEGRAM_WEBHOOK_URL=https://bot.example.com`,
   `TELEGRAM_WEBHOOK_SECRET` (généré).
5. `scripts\start.ps1 -Tunnel`. L'orchestrateur enregistre le webhook avec le
   secret ; chaque requête est vérifiée (`X-Telegram-Bot-Api-Secret-Token`).

Retour au polling : `TELEGRAM_MODE=polling` puis redémarrage (le webhook est supprimé automatiquement).
