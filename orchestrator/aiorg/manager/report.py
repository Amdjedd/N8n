"""Rendu du rapport de mission (Markdown, style audit)."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from ..models import AgentResponse, MissionPlan, Synthesis


def _bullets(items: list[str], empty: str = "_Aucun._") -> str:
    items = [i for i in items if i]
    return "\n".join(f"- {i}" for i in items) if items else empty


def render_report(mission: dict[str, Any], plan: MissionPlan, responses: dict[str, AgentResponse],
                  synthesis: Synthesis, debate: dict[str, Any] | None, actions: list[dict[str, Any]],
                  usage: dict[str, Any], names: dict[str, str]) -> str:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    lines = [
        f"# Rapport de mission {mission['id']}",
        "",
        f"**Demande :** {mission['request']}",
        f"**Date :** {now} · **Mode :** {plan.mode} · **Planification :** {plan.planner} · "
        f"**Complexité estimée :** {plan.complexity}",
        f"**Spécialistes :** {', '.join(names.get(a, a) for a in responses) or '—'}",
        "",
        "## 1. Synthèse",
        synthesis.summary or "_Synthèse indisponible._",
        "",
        "## 2. Constats consolidés",
        _bullets(synthesis.consolidated_findings),
        "",
        "## 3. Contradictions et arbitrage",
        _bullets(synthesis.contradictions, "_Aucune contradiction significative détectée._"),
    ]
    if synthesis.arbitration:
        lines += ["", f"**Arbitrage du Manager :** {synthesis.arbitration}"]
    if debate and debate.get("rounds"):
        lines += ["", f"Débat : {debate['rounds']} tour(s) · consensus : "
                      f"{'oui' if debate.get('consensus') else 'non'} · écart de confiance : "
                      f"{debate.get('confidence_spread', 0)}"]
        if debate.get("unresolved"):
            lines += ["Contestations non résolues :"]
            lines += [f"- {c['from']} → {c['target']} : {c['point']}" for c in debate["unresolved"]]
    lines += [
        "",
        "## 4. Recommandations",
        _bullets(synthesis.recommendations),
        "",
        "## 5. Positions des spécialistes",
    ]
    for aid, r in responses.items():
        lines += [f"### {names.get(aid, aid)} (`{aid}`) — confiance {r.confidence:.2f}",
                  r.position or "_—_"]
        if r.findings:
            lines += [_bullets(r.findings[:8])]
        if r.references:
            lines += [f"_Références :_ {'; '.join(r.references[:6])}"]
        lines.append("")
    lines += ["## 6. Actions proposées et statut d'approbation"]
    if actions:
        for a in actions:
            st = a["verdict"]
            label = {"auto": "autorisée (sans effet externe)", "required": f"EN ATTENTE d'approbation #{a.get('approval_id')}",
                     "deny": "REFUSÉE"}.get(st, st)
            cmd = f" — `{a['command']}`" if a.get("command") else ""
            lines.append(f"- [{a['risk']}] {a['agent_id']} · {a['type']} : {a['description']}{cmd} → **{label}**")
            if st == "deny":
                lines.append(f"  - motifs : {'; '.join(a.get('reasons', []))}")
    else:
        lines.append("_Aucune action proposée._")
    lines += [
        "",
        "## 7. Incertitudes",
        _bullets(synthesis.uncertainties),
        "",
        "## 8. Traçabilité et coûts",
        f"- Appels modèle : {usage.get('llm_calls', 0)} · messages inter-agents : {usage.get('messages', 0)} · "
        f"tokens : {usage.get('tokens', 0)} · coût cloud : {usage.get('cost_usd', 0):.4f} USD · "
        f"durée : {usage.get('elapsed_s', 0)} s",
    ]
    if usage.get("exhausted_reason"):
        lines.append(f"- ⚠ Mission close sur limite : {usage['exhausted_reason']} (rapport partiel)")
    lines.append(f"- Journal complet : `GET /missions/{mission['id']}/messages`")
    return "\n".join(lines)
