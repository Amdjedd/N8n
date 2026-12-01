"""Rendu du rapport de mission (Markdown, style audit)."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from ..models import AgentResponse, MissionPlan, Synthesis
from .verification import KIND_FR, STATUS_FR, VerificationReport

DECISION_FR = {"accepted": "verdict retenu", "corrected": "conclusion corrigée",
               "rejected": "maintenue contre l'avis du vérificateur", "uncertain": "signalée incertaine"}
OUTCOME_FR = {"revised": "position révisée", "maintained": "position maintenue", "failed": "sans réponse",
              "skipped": "non demandée (limite)"}


def _bullets(items: list[str], empty: str = "_Aucun._") -> str:
    items = [i for i in items if i]
    return "\n".join(f"- {i}" for i in items) if items else empty


def render_report(mission: dict[str, Any], plan: MissionPlan, responses: dict[str, AgentResponse],
                  synthesis: Synthesis, debate: dict[str, Any] | None, actions: list[dict[str, Any]],
                  usage: dict[str, Any], names: dict[str, str],
                  verification: VerificationReport | None = None) -> str:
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
    lines += ["", "## 4. Vérification indépendante"] + render_verification(verification, synthesis)
    lines += [
        "",
        "## 5. Recommandations",
        _bullets(synthesis.recommendations),
        "",
        "## 6. Positions des spécialistes",
    ]
    for aid, r in responses.items():
        lines += [f"### {names.get(aid, aid)} (`{aid}`) — confiance {r.confidence:.2f}",
                  r.position or "_—_"]
        if r.findings:
            lines += [_bullets(r.findings[:8])]
        if r.references:
            lines += [f"_Références :_ {'; '.join(r.references[:6])}"]
        lines.append("")
    lines += ["## 7. Actions proposées et statut d'approbation"]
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
        "## 8. Incertitudes",
        _bullets(synthesis.uncertainties),
        "",
        "## 9. Traçabilité et coûts",
        f"- Appels modèle : {usage.get('llm_calls', 0)} · messages inter-agents : {usage.get('messages', 0)} · "
        f"tokens : {usage.get('tokens', 0)} · coût cloud : {usage.get('cost_usd', 0):.4f} USD · "
        f"durée : {usage.get('elapsed_s', 0)} s",
    ]
    if usage.get("exhausted_reason"):
        lines.append(f"- ⚠ Mission close sur limite : {usage['exhausted_reason']} (rapport partiel)")
    lines.append(f"- Journal complet : `GET /missions/{mission['id']}/messages`")
    return "\n".join(lines)


def render_verification(v: VerificationReport | None, synthesis: Synthesis) -> list[str]:
    """Section rendue à partir du rapport du vérificateur lui-même (jamais réécrite par le Manager)."""
    if v is None:
        return ["_Vérification non effectuée._"]
    if v.status in ("disabled", "skipped"):
        return [f"_Non effectuée ({v.status}) : {v.reason or '—'}._"]
    if v.status in ("failed", "timeout"):
        return [f"**⚠ Vérification {'EXPIRÉE' if v.status == 'timeout' else 'EN ÉCHEC'}** : {v.reason}. "
                "Les conclusions ci-dessus ne sont PAS vérifiées."]
    c = v.counts()
    same = {True: "oui (indépendance assurée par le contexte et le protocole)", False: "non",
            None: "inconnu"}[v.same_model_as_authors]
    out = [f"**Verdict : {v.verdict}** · vérificateur `{v.verifier_id}` · modèle {v.model} · "
           f"même modèle que les auteurs : {same} · tours : {len(v.rounds)}",
           f"{c['verified']} vérifiée(s) · {c['contested']} contestée(s) · {c['incorrect']} incorrecte(s) · "
           f"{c['unverifiable']} non vérifiable(s)"]
    summary = next((r.summary for r in reversed(v.rounds) if r.summary), "")
    if summary:
        out += ["", f"> {summary}"]
    disp = {d.claim_id: d for d in synthesis.verification_disposition}
    out += ["", "| Id | Auteur | Affirmation | Type | Statut | Motif / correction | Décision du Manager |",
            "|---|---|---|---|---|---|---|"]
    for cl in v.final_claims:
        motif = cl.correction or cl.evidence or "—"
        if cl.notes:
            motif += " _(" + "; ".join(cl.notes) + ")_"
        d = disp.get(cl.id)
        dec = "—" if cl.status == "verified" else (
            f"{DECISION_FR[d.decision]}{' : ' + d.justification if d and d.justification else ''}" if d else "—")
        text = cl.text.replace("|", "/")[:160]
        out.append(f"| {cl.id} | {cl.agent_id} | {text} | {KIND_FR[cl.kind]} | {STATUS_FR[cl.status]} | "
                   f"{motif.replace('|', '/')[:300]} | {dec.replace('|', '/')[:200]} |")
    if v.contradictions:
        out += ["", "Contradictions détectées :"]
        out += [f"- {' ↔ '.join(ct.claims)} ({', '.join(ct.agents)}) : {ct.explanation}" for ct in v.contradictions]
    if v.unverified_assumptions:
        out += ["", "Hypothèses non vérifiées :", _bullets(v.unverified_assumptions)]
    if v.missing_information:
        out += ["", "Informations manquantes :", _bullets(v.missing_information)]
    if v.corrections:
        out += ["", "Corrections demandées aux auteurs :"]
        out += [f"- {co.agent_id} ({', '.join(co.claim_ids)}) : {OUTCOME_FR[co.status]}"
                + (f" — ⚠ port(s) retiré(s) sans demande : {', '.join(co.dropped)}" if co.dropped else "")
                for co in v.corrections]
    fc = v.final_check
    if fc is not None:
        out += ["", "**Contrôle de cohérence de la synthèse** (conclusions du Manager vérifiées après la synthèse) :"]
        if fc.status != "completed":
            out.append(f"- ⚠ {fc.status} : {fc.error}")
        else:
            counts = {s: sum(1 for c in fc.claims if c.status == s) for s in STATUS_FR}
            out.append("- " + " · ".join(f"{n} {STATUS_FR[s].lower()}" for s, n in counts.items() if n))
            for c in fc.claims:
                if c.status in ("incorrect", "contested"):
                    out.append(f"- {c.id} {STATUS_FR[c.status]} : « {c.text} » — {c.correction or c.evidence}")
    guards = [g for r in v.rounds for g in r.guards]
    if guards:
        out += ["", "Garde-fous appliqués : " + " ; ".join(guards[:10])]
    if v.reason:
        out += ["", f"_Note : {v.reason}._"]
    out += ["", "_Indépendance : " + " ; ".join(v.independence) + "._"]
    return out
