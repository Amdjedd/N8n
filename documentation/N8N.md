# Workflows n8n

n8n 2.49.8 (image `n8nio/n8n`), base PostgreSQL dédiée, interface :
http://localhost:5678. Les workflows sont dans `workflows/` et importés/publiés
par `install.ps1` (`n8n import:workflow`, `n8n publish:workflow`).

| Fichier | Déclencheur | Rôle |
|---|---|---|
| `approval/aiorg-approved-action-executor.json` | webhook `POST /webhook/aiorg-approved-action` | vérifie HMAC + fraîcheur, aiguille par type d'action, renvoie un compte rendu signé |
| `agents/aiorg-wazuh-alert-to-mission.json` | webhook `POST /webhook/aiorg-wazuh-alert` | jeton `X-Aiorg-Token`, filtre niveau ≥ `AIORG_WAZUH_MIN_LEVEL`, crée une mission **locale** SOC |
| `manager/aiorg-daily-briefing.json` | cron 08:17 | état, coûts, approbations → Telegram (sans appel IA) |
| `manager/aiorg-health-monitor.json` | toutes les 15 min | alerte si Ollama ou l'orchestrateur sont dégradés |

## 1. Brancher une exécution réelle (exécuteur)

Par défaut, le nœud « Aiguiller et exécuter » **n'exécute rien** et le compte rendu
l'indique. Pour une action réelle :

1. Créer les identifiants dans n8n (Credentials) : ex. SSH clé privée vers la VM de lab.
2. Remplacer la branche voulue par un nœud **SSH** / **HTTP Request** (API OPNsense,
   Wazuh) qui consomme `{{$json.action.command}}` / `{{$json.action.target}}`.
3. Conserver « Signer le compte rendu » → « Renvoyer le résultat » → « Répondre ».
4. `.env` : `AIORG_EXECUTOR=n8n`, redémarrer.

Conseil : commencer par des commandes en **lecture seule** et une liste blanche de
cibles dans le nœud. n8n 2.x désactive le nœud « Execute Command » par défaut : le
laisser désactivé (préférer SSH vers des VM de lab).

## 2. Intégration Wazuh (manager Wazuh 4.x — à adapter à votre version)

1. Exposer n8n sur l'interface du lab uniquement : `.env` → `N8N_BIND=192.168.56.1`
   (IP de l'adaptateur host-only), redémarrer.
2. Sur le manager Wazuh, script `/var/ossec/integrations/custom-aiorg.py` :

```python
#!/usr/bin/env python3
# Intégration personnalisée Wazuh -> n8n (aiorg). Arguments : alert_file api_key hook_url
import json, sys, urllib.request
alert = json.load(open(sys.argv[1]))
req = urllib.request.Request(sys.argv[3], data=json.dumps(alert).encode(),
                             headers={"Content-Type": "application/json", "X-Aiorg-Token": sys.argv[2]})
urllib.request.urlopen(req, timeout=10)
```

   et le lanceur `/var/ossec/integrations/custom-aiorg` (copie du lanceur shell d'une
   intégration existante, ex. `slack`, qui invoque le Python embarqué de Wazuh) ;
   `chmod 750`, `chown root:wazuh` sur les deux fichiers.
3. `/var/ossec/etc/ossec.conf` :

```xml
<integration>
  <name>custom-aiorg</name>
  <hook_url>http://192.168.56.1:5678/webhook/aiorg-wazuh-alert</hook_url>
  <api_key>VALEUR_DE_AIORG_WAZUH_WEBHOOK_TOKEN</api_key>
  <level>10</level>
  <alert_format>json</alert_format>
</integration>
```

4. `systemctl restart wazuh-manager`. Test : `curl -X POST -H "X-Aiorg-Token: …" -H "Content-Type: application/json" -d '{"rule":{"id":"5712","level":12,"description":"test"},"agent":{"name":"lab"}}' http://192.168.56.1:5678/webhook/aiorg-wazuh-alert`

## 3. Sécurité

- `N8N_BLOCK_ENV_ACCESS_IN_NODE=false` est nécessaire aux nœuds Code signés : ne
  jamais importer de workflow non revu (il pourrait lire les variables d'environnement).
- Les workflows sont livrés **inactifs** dans le JSON ; `install.ps1` les publie.
- Les identifiants des systèmes cibles restent dans le coffre chiffré de n8n.
