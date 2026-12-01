"""Trace d'exécution d'une mission pour le grand workflow.

Uniquement des événements RÉELS, relus depuis la base :
  - messages du bus (task, response, question, answer, challenge, review,
    verify, verification, correction_request, correction, decision, report,
    action_proposal) ;
  - table `usage` (quel agent a appelé quel modèle, tokens) ;
  - table `approvals` (demandes et décisions) ;
  - journal d'audit (création, vérification, fin / échec / arrêt).
Chaque événement indique les blocs et connexions du graphe à animer.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Any

from sqlalchemy import select

from ..db import approvals as approvals_t
from ..db import audit_log, usage
from ..utils.text import truncate

STATUS_FR = {"verified": "vérifiée", "contested": "contestée", "incorrect": "incorrecte",
             "unverifiable": "non vérifiable"}


def _iso(dt: Any) -> str:
    return dt.isoformat() if hasattr(dt, "isoformat") else str(dt)


def _agent_node(aid: str) -> str:
    if aid == "manager":
        return "manager_run"
    if aid == "verifier":
        return "verifier"
    if aid in ("owner", "broadcast"):
        return "owner" if aid == "owner" else "manager_run"
    return "agent:" + aid


def _ev(ts: Any, etype: str, title: str, nodes: list[str], edges: list[Any] | None = None,
        detail: str = "", dyn: list[dict[str, str]] | None = None, error: bool = False,
        **extra: Any) -> dict[str, Any]:
    eds = []
    for e in edges or []:
        if isinstance(e, tuple):
            eds.append({"id": e[0], "rev": bool(e[1])})
        else:
            eds.append({"id": e, "rev": False})
    return {"ts": _iso(ts), "_sort": ts, "type": etype, "title": title, "nodes": nodes, "edges": eds,
            "detail": truncate(detail or "", 700), "dyn": dyn or [], "error": error, **extra}


def build_trace(c: Any, mission_id: str) -> dict[str, Any] | None:
    m = c.manager.get_mission(mission_id)
    if not m:
        return None
    events: list[dict[str, Any]] = []
    created = m["created_at"]
    entry = "telegram_bot" if str(m.get("created_by", "")).startswith("owner:tg") else "rest_api"
    entry_edges = (["owner>telegram_bot", "telegram_bot>commands"] if entry == "telegram_bot"
                   else ["rest_api>commands"])
    events.append(_ev(created, "mission.created", f"Mission reçue ({m.get('created_by')})",
                      ["owner", entry, "commands", "manager_run"] if entry == "telegram_bot"
                      else [entry, "commands", "manager_run"],
                      entry_edges + ["commands>manager_run"], m["request"]))

    msgs = c.bus.history(mission_id)
    first_task_ts = next((x["created_at"] for x in msgs if x["type"] == "task"), None)
    corr_req_ids = {x["id"] for x in msgs if x["type"] == "correction_request"}
    for x in msgs:
        t, s, r = x["type"], x["sender"], x["recipient"]
        sn, rn = _agent_node(s), _agent_node(r)
        p = x.get("payload") or {}
        content = x.get("content") or ""
        base = {"msg_id": x["id"], "agent": s if s not in ("manager", "owner") else r, "model": x.get("model")}
        if t == "decision":
            if "verification_decision" in p:
                events.append(_ev(x["created_at"], "verification.decision", "Manager : corrections demandées",
                                  ["manager_run", "guards", "corrections"], ["guards>corrections"], content, **base))
            elif "verification_disposition" in p:
                events.append(_ev(x["created_at"], "verification.disposition",
                                  "Manager : prise de position sur la vérification",
                                  ["vreport", "manager_synth"], ["vreport>manager_synth"], content, **base))
            else:
                events.append(_ev(x["created_at"], "plan", "Plan du Manager",
                                  ["manager_run", "manager_plan", "registry"],
                                  ["manager_run>manager_plan", "manager_plan>registry"], content, **base))
        elif t == "task":
            second = content.startswith("Seconde consultation")
            events.append(_ev(x["created_at"], "task", f"Tâche → {r}" + (" (seconde consultation)" if second else ""),
                              (["manager_synth"] if second else ["manager_run"]) + ["consult", rn],
                              (["manager_synth>consult"] if second else ["manager_run>consult"]) + [f"consult>{rn}"],
                              content, **base))
        elif t == "response":
            events.append(_ev(x["created_at"], "response", f"Réponse de {s}", [sn, "consult", "bus"],
                              [(f"consult>{sn}", True), f"{sn}>bus"], content, **base))
        elif t in ("question", "answer"):
            events.append(_ev(x["created_at"], t, f"{'Question' if t == 'question' else 'Réponse'} {s} → {r}",
                              [sn, rn, "questions"], [], content,
                              dyn=[{"source": sn, "target": rn, "kind": t, "label": t}], **base))
        elif t == "challenge":
            events.append(_ev(x["created_at"], t, f"Contestation {s} → {r}", [sn, rn, "debate"], [], content,
                              dyn=[{"source": sn, "target": rn, "kind": "challenge", "label": "conteste"}], **base))
        elif t == "review":
            events.append(_ev(x["created_at"], t, f"Revue de {s} (tour {x['round']})", [sn, "debate"],
                              ["questions>debate"], content, **base))
        elif t == "correction":
            if x.get("in_reply_to") in corr_req_ids:
                events.append(_ev(x["created_at"], "correction", f"Correction de {s} (après vérification)",
                                  [sn, "corrections"], [(f"consult>{sn}", True), ("corrections>consult", True)],
                                  content, **base))
            else:
                events.append(_ev(x["created_at"], "refine", f"Position révisée par {s}", [sn, "questions"],
                                  ["consult>questions"], content, **base))
        elif t == "verify" and p.get("arbitration"):
            events.append(_ev(x["created_at"], "arbitration", f"Arbitrage aveugle : {len(p.get('claims') or [])} "
                              "objection(s) soumise(s) à un second examen", ["verifier", "guards"],
                              ["verifier>guards"], content, **base))
        elif t == "verification" and p.get("kind") == "arbitration":
            arb = p.get("arbitration") or []
            ko = [a for a in arb if a.get("outcome") in ("original", "both")]
            events.append(_ev(x["created_at"], "arbitration.result",
                              f"Arbitrage : {len(arb) - len(ko)} objection(s) confirmée(s), {len(ko)} rejetée(s)",
                              ["verifier", "guards"], ["verifier>guards"], content, error=bool(ko), **base))
        elif t == "verify":
            rnd = int(p.get("round", x.get("round") or 1))
            n = len(p.get("claims") or [])
            edges = ["verify_engine>verifier"] + (["corrections>verify_engine"] if rnd > 1 else
                                                   ["consult>verify_engine", "memory>verify_engine"])
            if p.get("final_check"):
                events.append(_ev(x["created_at"], "final_check", f"Contrôle de cohérence de la synthèse : {n} conclusion(s)",
                                  ["manager_synth", "verify_engine", "verifier"],
                                  ["manager_synth>verify_engine", "verify_engine>verifier"], content, **base))
                continue
            events.append(_ev(x["created_at"], "verify", f"Vérification indépendante (tour {rnd}) : {n} affirmation(s)",
                              ["verify_engine", "verifier"] + (["corrections"] if rnd > 1 else []), edges,
                              content, round=rnd, **base))
        elif t == "verification":
            status = p.get("status", "completed")
            claims = p.get("claims") or []
            counts: dict[str, int] = {}
            for cl in claims:
                counts[cl.get("status", "?")] = counts.get(cl.get("status", "?"), 0) + 1
            summ = ", ".join(f"{v} {STATUS_FR.get(k, k)}" for k, v in counts.items())
            err = status != "completed"
            events.append(_ev(x["created_at"], "verification",
                              f"Rapport du vérificateur ({status})" + (f" : {summ}" if summ else ""),
                              ["verifier", "vfail", "vreport"] if err else ["verifier", "guards", "vreport"],
                              ["verify_engine>vfail", "vfail>vreport"] if err else ["verifier>guards", "guards>vreport"],
                              p.get("error") or content, error=err, counts=counts, **base))
        elif t == "correction_request":
            events.append(_ev(x["created_at"], "correction_request", f"Demande de correction → {r}",
                              ["corrections", "consult", rn], ["corrections>consult", f"consult>{rn}"], content,
                              **base))
        elif t == "action_proposal":
            verdict = p.get("verdict")
            target = {"deny": "denied", "required": "approvals", "auto": "executor"}.get(verdict, "gate")
            events.append(_ev(x["created_at"], "action_proposal", f"Action proposée par {s} : {verdict}",
                              ["report", "gate", target], ["report>gate", f"gate>{target}"],
                              f"[{p.get('risk')}] {content}", error=verdict == "deny", **base))
        elif t == "report":
            events.append(_ev(x["created_at"], "report", "Rapport final → propriétaire",
                              ["manager_synth", "report", "notifications", "owner"],
                              ["manager_synth>report", "report>notifications", "notifications>owner"],
                              content, **base))

    # appels modèle réels (table usage)
    with c.db.connect() as conn:
        rows = conn.execute(select(usage).where(usage.c.mission_id == mission_id).order_by(usage.c.id)).mappings().all()
        appr = conn.execute(select(approvals_t).where(approvals_t.c.mission_id == mission_id)
                            .order_by(approvals_t.c.id)).mappings().all()
        audit_rows = conn.execute(select(audit_log).where(audit_log.c.ts >= created - timedelta(seconds=2))
                                  .order_by(audit_log.c.id).limit(5000)).mappings().all()
    for u in rows:
        aid = u["agent_id"] or "?"
        if aid == "manager":
            src = "manager_plan" if first_task_ts is None or u["ts"] <= first_task_ts else "manager_synth"
        elif aid == "verifier":
            src = "verifier"
        else:
            src = "agent:" + aid
        prov, model = u["provider"], u["model"]
        nodes = [src, "router"]
        edges = [f"{src}>router"]
        if prov == "ollama":
            nodes += ["ollama", "model:" + model]
            edges += ["router>ollama", "ollama>model:" + model]
        elif prov == "claude":
            nodes += ["claude"]
            edges += ["router>claude"]
        events.append(_ev(u["ts"], "llm", f"{aid} → {prov}/{model}", nodes, edges,
                          f"{u['tokens_in']} tokens entrée · {u['tokens_out']} tokens sortie · "
                          f"{u['cost_usd']:.4f} USD", agent=aid, model=f"{prov}/{model}"))
    for a in appr:
        events.append(_ev(a["requested_at"], "approval.requested", f"Approbation #{a['id']} demandée ({a['risk']})",
                          ["approvals", "tg_approval", "notifications"],
                          ["gate>approvals", "approvals>tg_approval", "tg_approval>notifications"],
                          f"{a['action_type']} : {(a['action'] or {}).get('description', '')}"))
        if a["decided_at"]:
            ok = a["status"] == "approved"
            events.append(_ev(a["decided_at"], "approval.decided", f"Approbation #{a['id']} : {a['status']}",
                              ["tg_approval", "approvals"] + (["executor"] if ok else []),
                              ["tg_approval>approvals"] + (["approvals>executor"] if ok else []),
                              f"décidée par {a['decided_by'] or '—'}", error=a["status"] in ("rejected", "expired")))
    for au in audit_rows:
        d = au["details"] or {}
        if d.get("mission_id") != mission_id:
            continue
        ev = au["event"]
        if ev == "mission.completed":
            events.append(_ev(au["ts"], "mission.completed", f"Mission terminée ({d.get('status')})",
                              ["manager_run", "audit"], ["manager_run>audit"], f"usage : {d.get('usage')}"))
        elif ev == "mission.failed":
            events.append(_ev(au["ts"], "mission.failed", "Mission en échec", ["manager_run", "errors", "audit"],
                              ["errors>manager_run"], d.get("error", ""), error=True))
        elif ev == "mission.stopped":
            events.append(_ev(au["ts"], "mission.stopped", "Mission arrêtée", ["manager_run", "killswitch"], [],
                              "", error=True))
        elif ev == "verification.completed":
            events.append(_ev(au["ts"], "verification.completed",
                              f"Vérification : {d.get('status')} · verdict {d.get('verdict')}",
                              ["vreport", "audit"], [], f"compteurs : {d.get('counts')} · modèle {d.get('model')}",
                              error=d.get("status") in ("failed", "timeout")))
    events.sort(key=lambda e: (e["_sort"], 0 if e["type"] == "mission.created" else 1))
    for i, e in enumerate(events):
        e.pop("_sort", None)
        e["seq"] = i
    verification = ((m.get("result") or {}).get("verification") or {})
    return {
        "mission": {"id": m["id"], "title": m["title"], "status": m["status"], "mode": m["mode"],
                    "created_at": _iso(m["created_at"]), "updated_at": _iso(m["updated_at"]),
                    "usage": m.get("usage") or {}, "error": m.get("error"),
                    "verification": {k: verification.get(k) for k in ("status", "verdict", "model",
                                                                     "same_model_as_authors", "reason")}
                    if verification else None},
        "events": events,
    }
