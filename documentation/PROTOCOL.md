# Protocole de communication inter-agents

## 1. Types de messages

| Type | Émetteur → destinataire | Sens |
|---|---|---|
| `decision` | manager → broadcast / owner | plan retenu ; corrections demandées après vérification ; prise de position sur le rapport de vérification |
| `task` | manager → spécialiste | sous-tâche |
| `response` | spécialiste → manager | analyse structurée (tour 0) |
| `question` | agent → agent | demande de précision |
| `answer` | agent → agent | réponse (sans nouvelle question : profondeur 1) |
| `correction` | agent → manager | position révisée après réponses, ou après une objection du vérificateur (`in_reply_to` = `correction_request`) |
| `review` | agent → manager | position lors d'un tour de débat |
| `challenge` | agent → agent | contestation argumentée (`minor`/`major`) |
| `verify` | manager → verifier | affirmations anonymisées à vérifier (tour 1, revérification tour 2) |
| `verification` | verifier → manager | rapport : verdict par affirmation, preuves, contradictions, manques, garde-fous |
| `correction_request` | manager → spécialiste | objections du vérificateur transmises à l'auteur |
| `action_proposal` | agent → manager | action + verdict de la passerelle |
| `report` | manager → owner | synthèse finale |
| `system` | — | événements |

Consultation : `GET /missions/{id}/messages` (ordre chronologique garanti).

## 2. Exemple : « analyse de vulnérabilité »

```
[0] decision   manager → broadcast       mode=debate, [cyber-expert, network-expert, dev-expert]
[0] task       manager → cyber-expert    …
[0] response   network-expert → manager  « Exposition à confirmer »
[0] question   network-expert → cyber-expert  « Quels services écoutent, sur quelles interfaces ? »
[0] answer     cyber-expert → network-expert  « SSH 22/tcp sur toutes les interfaces »
[0] correction network-expert → manager  position révisée
[1] challenge  cyber-expert → network-expert  « Risque sous-estimé : SSH sans MFA »
[1] review     … (chaque participant)
[2] review     … aucune contestation ⇒ consensus, arrêt du débat
[0] action_proposal cyber-expert → manager  nmap -sV 192.168.56.10 → approbation requise
[0] report     manager → owner
```

## 3. Règles de déclenchement

- **Questions** : traitées après le tour 0, au plus `max_questions_per_agent` (2) par
  agent, uniquement vers des agents actifs ; l'agent interrogé ne peut pas relancer.
- **Débat** : si mode `debate`, ou contestations au tour 0, ou écart de confiance
  > `confidence_spread_threshold` (0,4). Au plus `max_rounds` (3) tours ; arrêt dès
  qu'un tour ne produit aucune contestation.
- **Vérification indépendante** : après les réponses (et le débat), avant la synthèse, pour les
  modes listés dans `verification.modes` ; affirmations incorrectes/contestées renvoyées à leur
  auteur (≤ `max_corrections`), puis un tour de revérification. Voir
  [VERIFICATION.md](VERIFICATION.md).
- **Seconde consultation** : demandée par la synthèse si une information manquante est
  décisive ; au plus une, sur 2 agents.

## 4. Limites (config/limits.yaml)

`max_rounds 3` · `max_messages 60` · `max_llm_calls 30` · `max_tokens 120 000` ·
`max_cost_usd 0,50` · `max_seconds 1800` · `max_specialists 4`. Dépassement ⇒
rapport partiel (statut `partial`, motif indiqué).

## 5. Contexte transmis à chaque appel

Instructions de l'agent + protocole + tâche + ≤ 3 souvenirs individuels + ≤ 3
souvenirs collectifs (≤ 3 000 caractères) + positions résumées des pairs
(≤ 900 caractères chacune) : un seul message utilisateur, jamais l'historique complet.
