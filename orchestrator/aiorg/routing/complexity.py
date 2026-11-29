"""Estimation heuristique (gratuite) de la complexité d'une tâche.

Sert à décider l'escalade vers le profil "reasoning" (Claude) sans
dépenser un appel modèle pour le savoir.
"""
from __future__ import annotations

import re

HIGH_MARKERS = re.compile(
    r"(architecture|threat model|modèle de menace|chaîne d'attaque|kill chain|forensi|"
    r"réponse à incident|incident majeur|ransomware|apt\b|arbitr|contradiction|"
    r"audit complet|stratégie|plan de remédiation|analyse approfondie|corrél|"
    r"active directory|kerberos|cloud|zero trust|conformité|iso 27001|nis ?2)",
    re.IGNORECASE,
)
LOW_MARKERS = re.compile(
    r"^(liste|résume|resume|traduis|reformule|donne-moi|quelle est|qu'est-ce)",
    re.IGNORECASE,
)


def estimate_complexity(text: str, mode: str = "consult") -> str:
    text = text or ""
    score = 0
    if len(text) > 1500:
        score += 2
    elif len(text) > 500:
        score += 1
    score += min(3, len(HIGH_MARKERS.findall(text)))
    if mode == "debate":
        score += 1
    if LOW_MARKERS.search(text.strip()) and len(text) < 300:
        score -= 2
    if score >= 3:
        return "high"
    if score >= 1:
        return "medium"
    return "low"
