# Agents : registre, création, permissions

## 1. Agents actifs à l'installation

| id | Nom | Département | Profil |
|---|---|---|---|
| `manager` | Manager (Directeur) | direction | `manager` |
| `cyber-expert` | Expert Cybersécurité (SOC / Pentest / Blue Team) | cybersecurity | `analysis` |
| `network-expert` | Expert Réseau & Firewall | cybersecurity | `analysis` |
| `dev-expert` | Expert Développement (Python / API / DevOps) | development | `local-code` |

Définitions : `agents/manager.yaml`, `agents/<département>/<id>.yaml`. Une
nouvelle `version:` dans un YAML builtin met à jour l'agent au prochain démarrage.

## 2. Catalogue (35 spécialistes activables)

`agents/catalog.yaml` — activation sans appel IA, permissions sûres :

```
/catalog                      liste (✓ = déjà présent)
/activate ad-security-expert  activer
/disable ad-security-expert   désactiver (réversible)
```

## 3. Création dynamique

```
Crée-moi un spécialiste en sécurité Active Directory
/create forensique mémoire Windows (Volatility 3)
```

La fabrique (`registry/factory.py`) :
1. définit rôle, compétences, alias, département, profil modèle (via le profil `manager`,
   ou gabarit si aucun modèle n'est disponible) ;
2. rédige les instructions système et **ajoute des règles système non modifiables** ;
3. normalise l'identifiant (unique), borne les longueurs, valide le profil ;
4. **impose le jeu de permissions sûr**, quel que soit le contenu généré ;
5. enregistre l'agent (audit `agent.created`) : il est immédiatement sélectionnable
   par le planificateur et joignable par les autres agents ; sa mémoire individuelle
   se constitue à l'usage.

Si un **agent** propose de créer un spécialiste, une approbation `agent.create` est exigée.

## 4. Modification et suppression

```
/agent network-expert                      fiche
/edit network-expert profile reasoning     profil modèle
/edit network-expert skills BGP, OSPF      compétences (liste)
/edit network-expert prompt <texte>        instructions système
/delete network-expert confirmer           suppression définitive
```

Le Manager ne peut être ni désactivé ni supprimé. API : `PATCH /agents/{id}`,
`POST /agents/{id}/enable|disable`, `DELETE /agents/{id}`.

## 5. Permissions

| Permission | Niveau | Effet |
|---|---|---|
| `memory.read`, `memory.write.individual`, `memory.propose.collective` | sûre | mémoire |
| `agents.consult` | sûre | poser des questions aux collègues |
| `actions.propose`, `scripts.draft` | sûre | proposer des actions / rédiger des scripts |
| `exec.lab` | élevée | proposer `exec.command` (toujours soumis à approbation) |
| `offensive.lab` | élevée | proposer `offensive.test` (lab uniquement, approbation) |
| `network.external` | élevée | `external.access` |
| `comms.external` | élevée | `communication.external` |
| `deploy` | élevée | `deploy.production` |
| `spend` | élevée | `spend` |

```
/grant cyber-expert offensive.lab confirmer
/revoke cyber-expert offensive.lab
```

Une permission élevée **n'exécute rien** : elle autorise seulement à *proposer*
l'action, qui reste soumise à la passerelle et à votre approbation. Sans elle, la
proposition est refusée d'office (motif journalisé).
