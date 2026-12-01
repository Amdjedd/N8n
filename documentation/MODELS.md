# Modèles IA : étude matérielle, sélection et coûts

## 1. Contexte matériel

HP, **64 Go de RAM**, processeur **Intel**, GPU non précisé. Hypothèse prudente :
inférence **CPU** (Ollama n'accélère pas officiellement les iGPU Intel ; une carte
NVIDIA dédiée changerait fortement les débits — `install.ps1` inventorie le GPU).

Règles d'occupation mémoire (quantification Q4_K_M, valeurs indicatives) :
RAM ≈ taille du fichier modèle + contexte (≈ 0,5–2 Go pour 8 k tokens). Garder
≥ 12 Go pour Windows, Docker Desktop (WSL2) et PostgreSQL/n8n.

## 2. Candidats (tailles approximatives des fichiers Ollama — à vérifier avec `ollama show`)

| Modèle | Taille ≈ | Usage | Débit CPU indicatif* |
|---|---|---|---|
| `qwen3:8b` | 5,2 Go | rapide, généraliste, JSON fiable | moyen |
| `llama3.1:8b` | 4,9 Go | secours généraliste | moyen |
| `gemma3:12b` | 8,1 Go | analyse | lent-moyen |
| `qwen3:14b` | 9,3 Go | analyse, meilleur raisonnement | lent |
| `qwen2.5-coder:14b` | 9,0 Go | code, scripts | lent |
| `qwen3:30b-a3b` | 19 Go | **MoE (~3 G paramètres actifs)** : qualité d'un ~30 B, vitesse proche d'un petit modèle | moyen |
| `qwen3:32b` | 20 Go | dense, qualité élevée | très lent sur CPU |
| `llama3.3:70b` | 43 Go | tient en RAM mais inutilisable en interactif sur CPU | ❌ |
| `nomic-embed-text` | 0,27 Go | embeddings mémoire (768 dim.) | rapide |
| `deepseek-r1:8b` | ~5 Go | raisonnement (modèle « thinking », distillé) | lent (longues chaînes de pensée) |
| `deepseek-r1:14b` | ~9 Go | raisonnement local plus solide | très lent sur CPU |
| `deepseek-r1:32b` | ~20 Go | raisonnement, qualité supérieure | inutilisable en interactif sur CPU |

> **À confirmer sur le HP** : l'accès à `ollama.com` est bloqué depuis l'environnement cloud ; noms
> exacts, tailles et quantifications seront relevés sur la machine (`ollama pull` puis `ollama show
> <modèle>`) avant toute adoption. Les DeepSeek complets (V3 / R1 671B) sont hors de portée de 64 Go.

\* Les débits dépendent du CPU exact (cœurs, AVX2/AVX-512), de la mémoire et du
contexte : mesurer sur le HP (`ollama run <modèle> --verbose` affiche les tokens/s).

## 3. Recommandation (à valider par le propriétaire — aucun téléchargement automatique)

| Palier | Modèles | Disque | Couverture |
|---|---|---|---|
| Minimal | `qwen3:8b`, `nomic-embed-text` | ~5,5 Go | tous les profils locaux fonctionnent |
| Conseillé | + `qwen3:30b-a3b` | ~25 Go | analyses de meilleure qualité à coût CPU raisonnable |
| Développement | + `qwen2.5-coder:14b` | ~34 Go | profil `local-code` dédié |

```powershell
ollama pull qwen3:8b
ollama pull nomic-embed-text
# puis, si validé :
ollama pull qwen3:30b-a3b
```

Variables Ollama utiles (utilisateur Windows, puis redémarrer Ollama) :
`OLLAMA_KEEP_ALIVE=10m` (déjà demandé par requête), `OLLAMA_MAX_LOADED_MODELS=2`,
`OLLAMA_NUM_PARALLEL=1` (CPU) — chaque modèle chargé occupe sa taille en RAM.

## 4. Routage (config/models.yaml)

| Profil | Utilisé par | Chaîne (premier disponible) |
|---|---|---|
| `local-fast` | tâches simples | qwen3:8b → llama3.1:8b → qwen2.5:7b → gemma3:4b |
| `local-code` | `dev-expert` | qwen2.5-coder:14b → qwen3:14b → qwen2.5-coder:7b → qwen3:8b |
| `analysis` | `cyber-expert`, `network-expert` | qwen3:30b-a3b → qwen3:14b → gemma3:12b → qwen3:8b → llama3.1:8b → Claude |
| `reasoning` | escalade (complexité élevée) | Claude Opus 5.5 (effort medium) → qwen3:30b-a3b → … |
| `manager` | planification, synthèse | Claude Opus 5.5 (effort high) → qwen3:30b-a3b → … |
| `verification` | vérificateur indépendant (`verifier`, ADR-018) | gemma3:12b → qwen3:30b-a3b → qwen3:14b → Claude |

**Vérificateur et diversité de modèle.** Le vérificateur gagne à utiliser un modèle *différent* de
celui des auteurs (erreurs moins corrélées). Depuis le 2026-12-01 : `gemma3:12b` (famille Gemma)
vérifie, les spécialistes et l'arbitre aveugle restent sur `qwen3:30b-a3b` (mesures en §6 bis).
`qwen3:8b` est exclu du vérificateur (il invente des faits). Claude pourra s'ajouter plus tard comme
modèle de comparaison (`config/local/models.yaml`).

- Sans clé Anthropic : tout fonctionne en local (les candidats Claude sont ignorés).
- Mission `--local` : candidats cloud exclus quelle que soit la complexité.
- Un modèle non installé est **ignoré**, jamais téléchargé.
- Échecs répétés d'un fournisseur ⇒ exclusion temporaire (circuit breaker 120 s).

## 5. Coûts Claude (tarifs API publics, cache 2026-11 — vérifier sur anthropic.com/pricing)

| Modèle | Entrée $/M tokens | Sortie $/M tokens |
|---|---|---|
| `claude-opus-5-5` (défaut) | 4,00 | 20,00 |
| `claude-sonnet-5-5` | 2,00 | 10,00 |
| `claude-haiku-5-5` | 0,10 | 0,50 |

Estimation indicative d'une mission où seul le Manager utilise Claude Opus 5.5
(plan ≈ 2 k/1 k tokens, synthèse ≈ 6 k/2 k) : (8 000 × 4 + 3 000 × 20) / 10⁶ ≈ **0,09 $**.
La réflexion adaptative est facturée comme des tokens de sortie : le coût réel est
mesuré et enregistré (`/budget`, table `usage`).

Garde-fous : `max_cost_usd` par mission (0,50 $), `AIORG_DAILY_BUDGET_USD` (2,00 $),
estimation avant chaque appel cloud, repli local automatique si le budget est atteint.
Le choix d'un modèle Claude moins cher relève du propriétaire (`config/local/models.yaml`).

## 6 bis. Mesures réelles sur le HP (2026-11-30)

HP ZBook 8 G1i, Intel Core Ultra 7 255H (16 cœurs), 64 Go, Intel Arc Pro 140T intégré, Ollama 0.40.19.
Conditions de l'orchestrateur (`/api/chat`, `num_ctx` 8192, pensée par défaut), 3 essais par prompt.

| Modèle (taille relevée) | Génération CPU | Génération iGPU | RAM (`ollama ps`) | Chargement à froid CPU / iGPU |
|---|---|---|---|---|
| `qwen3:8b` (5,2 Go) | 10,1 tok/s | 12,7 tok/s | 6,2 Go | 3,3 s / 6,8 s |
| `qwen3:30b-a3b` (18–19 Go) | 21,0 tok/s | 21,4 tok/s | 18,2 Go | 10,1 s / 19,6 s |
| `nomic-embed-text` (274 Mo) | — | — | < 1 Go | — |

- Le MoE 30b-a3b est **deux fois plus rapide** que le 8b dense, pour une qualité supérieure.
- Durées de mission mesurées : consultation d'un spécialiste (qwen3:8b, CPU) 494 s pour 4 appels ;
  débat à 3 (2 tours, questions et contestations) 15 appels en 1 858 s, arrêté par `max_seconds` avant
  la synthèse → `config\local\limits.yaml` porte `max_seconds` à 3600 sur ce poste.
- Qualité : le 8b invente des faits (ports Wazuh 12200-12202 au lieu de 1514/1515/55000) ;
  réserver les analyses au 30b-a3b ou à Claude.

### Vérificateur indépendant (v0.3.0, `qwen3:30b-a3b`, iGPU)

| Mesure | Valeur |
|---|---|
| Vérification de 8 affirmations (mission réelle) | 329 s, 1 687 tokens entrée / 5 821 sortie |
| Revérification de 9 affirmations, budget 6 000 | **tronquée** (6 000 / 6 000) → budget porté à 12 000, contexte 16 384 |
| Sonde de détection, 5 affirmations (dont 3 piégées) | 181 s, 1 289 / 2 870 tokens, **5/5 verdicts justes** |
| Mission complète avec vérification + corrections + seconde consultation | 11 appels, 36,5 min |
| Vérification + arbitrage aveugle (2 objections), mission « single » | 232 s ; mission complète 6 appels, 16 min |

La réflexion de qwen3 consomme l'essentiel des tokens de sortie : un rapport de vérification
exige un budget nettement supérieur à une réponse de spécialiste.

### `gemma3:12b` comme vérificateur (installé le 2026-12-01 avec l'accord du propriétaire)

Fiche relevée (`ollama show`) : 11,8 G paramètres, Q4_K_M, 8,2 Go disque, contexte max. 131 072,
pas de mode « réflexion ». Débit (même banc que §6 bis, iGPU, `100% GPU`) :

| Mesure | gemma3:12b | rappel qwen3:30b-a3b |
|---|---|---|
| Génération | 6,2 – 7,6 tok/s (dense 12 B) | 21 tok/s (MoE, ~3 B actifs) |
| Lecture du prompt | 75 – 263 tok/s | — |
| RAM chargé (contexte 8 192) | 7,8 – 8,4 Go | 18,2 Go |
| Chargement à froid | 11,1 s | 19,6 s |

Banc de **qualité** du vérificateur (10 affirmations à vérité connue : 5 vraies, 4 fausses, 1 propre
au lab ; 3 essais ; `scratchpad` : `bench_verifier.py`) :

| Vérificateur | Score | Fausses accusations (fait vrai jugé faux) | Durée / essai | Tokens produits |
|---|---|---|---|---|
| **gemma3:12b** | **9,5 / 10** (stable) | **0 / 3 essais** | 158 – 184 s | ~1 150 |
| qwen3:30b-a3b | 9,3 / 10 (9 ; 9 ; 10) | **2 / 3 essais** (1515/tcp jugé faux) | 225 – 303 s | 3 900 – 5 700 |

Plus lent par token mais sans réflexion, gemma3:12b vérifie plus vite et sans fausse accusation ;
sa seule imprécision est prudente (12200-12202 « contestée » au lieu d'« incorrecte »).
**Décision** : profil `verification` = gemma3:12b → qwen3:30b-a3b → qwen3:14b → Claude ;
`model_diversity: prefer` : vérificateur ≠ modèle des auteurs, arbitre aveugle ≠ modèle du
vérificateur (donc qwen3:30b-a3b). RAM mesurée en mission avec le contexte 16 384 (réglage
global depuis le 2026-12-01) : qwen3:30b-a3b 18,8 Go, gemma3:12b 7,8 Go, nomic-embed-text 0,3 Go,
soit ~27 Go simultanés sur 64 Go.

## 6. GPU Intel Arc et Vulkan

- Fait vérifié (notes de version Ollama, v0.40.17 du 10/11/2026) : Ollama dispose d'un backend
  **Vulkan** et a corrigé des problèmes d'allocation sur les **GPU intégrés Windows**. Dernière
  version stable relevée : **v0.40.19** (26/11/2026).
- Non vérifié depuis le cloud : variable d'activation éventuelle, statut expérimental, prise en
  charge précise de votre modèle d'Arc. À établir sur le HP, sans présupposé :
  1. `ollama --version` ; journal de démarrage d'Ollama (`%LOCALAPPDATA%\Ollama\server.log`) :
     bibliothèque GPU détectée (Vulkan / Intel) ou CPU seul ;
  2. charger un modèle puis `ollama ps` : colonne **PROCESSOR** (`100% GPU`, `x%/y% CPU/GPU` ou `100% CPU`) ;
  3. Gestionnaire des tâches → GPU → « Calcul » pendant une génération ;
  4. comparer les tokens/s (`ollama run <modèle> --verbose`) avec et sans accélération.
- Un GPU Arc **intégré** partage la RAM système : il accélère le calcul mais n'ajoute pas de mémoire.
  Aucun rapport ne présentera un modèle comme « sur GPU » sans la preuve de `ollama ps`.

Profils DeepSeek : `local-reasoning` (deepseek-r1:14b → 8b → qwen3:30b-a3b → qwen3:8b), et
DeepSeek en secours local du profil `reasoning`. Un modèle non installé est ignoré.
