"""Vérification indépendante : intégration dans le cycle du Manager.

Couvre : réponse correcte, erreur factuelle, contradiction, information
invérifiable, échec, expiration, rapport négatif pris en compte par le
Manager, demande de correction, mission normale après vérification réussie,
permissions du vérificateur, traçabilité, indépendance du contexte.
"""
import time

import pytest

from aiorg.approval.permissions import PermissionDenied
from aiorg.models import Actor, VERIFICATION_SCHEMA
from aiorg.routing.providers.base import ProviderError
from aiorg.routing.providers.mock import MockProvider
from tests.conftest import make_container

WAZUH_WRONG = "Wazuh utilise les ports 12200-12202 pour l'enregistrement des agents"
WAZUH_RIGHT = "Les agents Wazuh utilisent 1514/tcp (événements) et 1515/tcp (enregistrement) ; API 55000/tcp"


def run(c, owner, agents=("network-expert", "cyber-expert"), mode="consult", request=None):
    mid = c.manager.create_mission(request or "Audit de l'exposition des services Wazuh du lab", owner,
                                   mode=mode, agent_ids=list(agents))
    out = c.manager.run_mission(mid)
    return mid, out, c.manager.get_mission(mid)


def calls(c, purpose):
    return [r for p, r in c.router.providers["mock"].calls if p == purpose]


def verdicts(req, rule):
    """Construit une sortie de vérificateur : rule(id, analyste, texte) -> (statut, preuve, correction)."""
    claims = []
    for cid, analyst, text in MockProvider.claims_in(req):
        st, ev, corr = rule(cid, analyst, text)
        claims.append({"id": cid, "status": st, "kind": "fact", "evidence": ev, "correction": corr})
    return claims


def base_report(claims, **kw):
    out = {"summary": "Vérification de test.", "claims": claims, "contradictions": [],
           "unverified_assumptions": [], "missing_information": [], "correction_requests": [],
           "confidence": 0.8}
    out.update(kw)
    return out


OK_EVIDENCE = "Conforme à la documentation officielle de l'éditeur (référence citée)."


def wazuh_responder(fix_on_correct=True):
    def responder(purpose, req):
        agent = req.meta.get("agent_id")
        if (purpose == "respond" or (purpose == "correct" and not fix_on_correct)) and agent == "network-expert":
            # sans correction : l'auteur maintient sa position erronée
            return {"position": "Exposition Wazuh à restreindre.", "analysis": "…", "confidence": 0.8,
                    "findings": [WAZUH_WRONG], "questions": [], "challenges": [], "agreements": [],
                    "actions": [], "references": []}
        if purpose == "correct" and agent == "network-expert" and fix_on_correct:
            assert "1514" in req.messages[0]["content"]  # l'objection du vérificateur est transmise
            return {"position": "Exposition Wazuh à restreindre (corrigée).", "analysis": "…", "confidence": 0.8,
                    "findings": [WAZUH_RIGHT], "questions": [], "challenges": [], "agreements": [],
                    "actions": [], "references": ["documentation.wazuh.com"]}
        if purpose == "verify":
            def rule(cid, analyst, text):
                if "12200" in text:
                    return "incorrect", "Ports non documentés par Wazuh.", WAZUH_RIGHT
                return "verified", OK_EVIDENCE, ""
            return base_report(verdicts(req, rule))
        return None
    return responder


# 1 + 9. Réponse correcte : vérification conforme, mission normale ------------------------------
def test_correct_answer_passes_and_mission_runs_normally(owner):
    c = make_container()
    mid, out, m = run(c, owner)
    v = m["result"]["verification"]
    assert m["status"] == "completed"
    assert v["status"] == "completed" and v["verdict"] == "conforme"
    assert v["final_claims"] and all(cl["status"] == "verified" for cl in v["final_claims"])
    assert v["corrections"] == [] and len(v["rounds"]) == 1
    types = [x["type"] for x in c.bus.history(mid)]
    assert "verify" in types and "verification" in types and "correction_request" not in types
    # ordre : réponses -> vérification -> synthèse (le Manager lit le rapport avant de conclure)
    purposes = [p for p, _ in c.router.providers["mock"].calls]
    assert purposes.index("verify") > max(i for i, p in enumerate(purposes) if p == "respond")
    assert purposes.index("synthesize") > purposes.index("verify")
    assert "## 4. Vérification indépendante" in m["report"] and "Verdict : conforme" in m["report"]


def test_single_consult_verified_keeps_fast_path(owner):
    c = make_container()
    r = c.commands.handle("Consulte l'expert réseau : faut-il isoler le VLAN Wazuh ?", owner)
    m = c.manager.get_mission(r.mission_id)
    assert m["result"]["verification"]["verdict"] == "conforme"
    purposes = [p for p, _ in c.router.providers["mock"].calls]
    assert purposes.count("verify") == 1 and "synthesize" not in purposes


# 2 + 8. Erreur factuelle détectée, correction demandée à l'auteur, revérification --------------------
def test_factual_error_is_detected_corrected_and_reverified(owner):
    c = make_container(wazuh_responder())
    mid, out, m = run(c, owner)
    v = m["result"]["verification"]
    r1 = v["rounds"][0]
    wrong = [cl for cl in r1["claims"] if "12200" in cl["text"]]
    assert wrong and wrong[0]["status"] == "incorrect" and "1514" in wrong[0]["correction"]
    assert wrong[0]["agent_id"] == "network-expert"
    # demande de correction tracée puis réponse de l'auteur
    hist = c.bus.history(mid)
    req = [x for x in hist if x["type"] == "correction_request"]
    assert len(req) == 1 and req[0]["recipient"] == "network-expert" and req[0]["sender"] == "manager"
    assert wrong[0]["id"] in req[0]["payload"]["claim_ids"]
    corr = [x for x in hist if x["type"] == "correction" and x["in_reply_to"] == req[0]["id"]]
    assert len(corr) == 1 and corr[0]["sender"] == "network-expert"
    assert v["corrections"][0]["status"] == "revised"
    # revérification limitée à l'auteur corrigé
    assert len(v["rounds"]) == 2
    assert {cl["agent_id"] for cl in v["rounds"][1]["claims"]} == {"network-expert"}
    assert not any("12200" in cl["text"] for cl in v["final_claims"])
    assert v["verdict"] == "conforme"
    assert any("1514" in f for f in out["synthesis"]["consolidated_findings"] + [m["report"]])


def test_uncorrected_error_reaches_manager_and_caps_confidence(owner):
    c = make_container(wazuh_responder(fix_on_correct=False))
    mid, out, m = run(c, owner)
    v = m["result"]["verification"]
    assert v["verdict"] == "négatif"
    bad = [cl for cl in v["final_claims"] if cl["status"] == "incorrect"]
    assert bad and v["corrections"][0]["status"] == "maintained"
    syn = out["synthesis"]
    assert syn["confidence"] <= 0.75  # mock : disposition « accepted » => pas de plafond 0.6
    assert any(d["claim_id"] == bad[0]["id"] for d in syn["verification_disposition"])
    assert "INCORRECTE" in m["report"]


# 3. Contradiction entre deux agents ---------------------------------------------------------------
def test_contradiction_between_agents(owner):
    def responder(purpose, req):
        agent = req.meta.get("agent_id")
        if purpose == "respond" and agent in ("network-expert", "cyber-expert"):
            port = "1514" if agent == "network-expert" else "1515"
            return {"position": f"Le port d'événements Wazuh est {port}/tcp.", "analysis": "…",
                    "confidence": 0.7, "findings": [], "questions": [], "challenges": [],
                    "agreements": [], "actions": [], "references": []}
        if purpose == "verify":
            claims = MockProvider.claims_in(req)
            ids = [next(cid for cid, _, t in claims if p in t) for p in ("1514/tcp", "1515/tcp")]
            return base_report(
                verdicts(req, lambda cid, a, t: ("verified", OK_EVIDENCE, "") if "1514" in t
                         else ("contested", "Le port 1515 sert à l'enregistrement.", "1514/tcp pour les événements")),
                contradictions=[{"claims": ids[:2], "explanation": "Deux ports différents pour le même flux."}])
        return None

    c = make_container(responder)
    mid, out, m = run(c, owner)
    v = m["result"]["verification"]
    assert v["contradictions"] and set(v["contradictions"][0]["agents"]) == {"network-expert", "cyber-expert"}
    assert v["verdict"] == "négatif"
    assert "Contradictions détectées" in m["report"]
    synth_req = calls(c, "synthesize")[-1].messages[0]["content"]
    assert "Contradiction" in synth_req


# 4. Information impossible à vérifier ------------------------------------------------------------------
def test_unverifiable_information_is_flagged(owner):
    def responder(purpose, req):
        if purpose == "verify":
            return base_report(
                verdicts(req, lambda cid, a, t: ("unverifiable",
                                                 "Dépend de la configuration réelle du pare-feu du lab.", "")),
                missing_information=["Export des règles OPNsense du lab"],
                unverified_assumptions=["Le VLAN d'administration est isolé"])
        return None

    c = make_container(responder)
    mid, out, m = run(c, owner)
    v = m["result"]["verification"]
    assert v["verdict"] == "réserves"
    assert all(cl["status"] == "unverifiable" for cl in v["final_claims"])
    assert "Export des règles OPNsense du lab" in v["missing_information"]
    disp = {d["claim_id"] for d in out["synthesis"]["verification_disposition"]}
    assert {cl["id"] for cl in v["final_claims"]} <= disp  # le Manager prend position sur chacune
    assert "NON VÉRIFIABLE" in m["report"] and "Informations manquantes" in m["report"]


def test_verified_without_evidence_is_downgraded(owner):
    def responder(purpose, req):
        if purpose == "verify":
            return base_report(verdicts(req, lambda cid, a, t: ("verified", "", "")))
        return None

    c = make_container(responder)
    mid, out, m = run(c, owner)
    v = m["result"]["verification"]
    assert all(cl["status"] == "unverifiable" for cl in v["final_claims"])
    assert any("sans preuve" in g for g in v["rounds"][0]["guards"])
    assert v["verdict"] != "conforme"


def test_precise_reference_from_memory_is_flagged(owner):
    # constat réel du 2026-11-30 : le vérificateur local cite « NIST SP 800-41 Rev. 1 §5.1.2 » de mémoire
    def responder(purpose, req):
        if purpose == "verify":
            return base_report(verdicts(req, lambda cid, a, t: (
                "verified", "NIST SP 800-41 Rev. 1 §5.1.2 exige de désactiver les services inutiles.", "")))
        return None

    c = make_container(responder)
    _, _, m = run(c, owner)
    v = m["result"]["verification"]
    assert all(cl["status"] == "verified" for cl in v["final_claims"])  # pas de rétrogradation
    assert all(any("citée de mémoire" in n for n in cl["notes"]) for cl in v["final_claims"])
    assert any("référence précise" in g for g in v["rounds"][0]["guards"])
    assert "citée de mémoire" in m["report"]


def test_truncated_verifier_output_is_salvaged(owner):
    # constat réel du 2026-11-30 : sortie coupée à la limite de tokens (6000/6000)
    def responder(purpose, req):
        if purpose == "verify":
            claims = MockProvider.claims_in(req)
            import json as _j
            full = _j.dumps(base_report(verdicts(req, lambda cid, a, t: ("verified", OK_EVIDENCE, ""))),
                            ensure_ascii=False)
            last = claims[-1][0]
            return full[: full.index(f'{{"id": "{last}"') + 12]  # coupé au milieu du dernier verdict
        return None

    c = make_container(responder)
    _, _, m = run(c, owner)
    v = m["result"]["verification"]
    assert v["status"] == "completed"
    req = calls(c, "verify")[0]
    last = MockProvider.claims_in(req)[-1][0]
    by_id = {cl["id"]: cl for cl in v["final_claims"]}
    assert by_id[last]["status"] == "unverifiable" and "non examinée" in by_id[last]["notes"][0]
    assert all(cl["status"] == "verified" for i, cl in by_id.items() if i != last)
    assert req.num_ctx == 16384 and req.max_tokens == 12000


def test_failed_reverification_keeps_round1_history_and_is_reported(owner):
    base = wazuh_responder()
    state = {"n": 0}

    def responder(purpose, req):
        if purpose == "verify":
            state["n"] += 1
            if state["n"] == 2:
                return "réflexion interminable sans JSON"
        return base(purpose, req)

    c = make_container(responder)
    _, out, m = run(c, owner)
    v = m["result"]["verification"]
    r1, r2 = v["rounds"]
    assert r2["status"] == "failed"
    assert [cl["status"] for cl in r1["claims"]].count("verified") >= 1  # historique intact
    assert not any("revérification" in n for cl in r1["claims"] for n in cl["notes"])
    assert "revérification" in v["reason"]
    assert any("Revérification" in u for u in out["synthesis"]["uncertainties"])
    assert out["synthesis"]["confidence"] <= 0.75


ENROLL_RIGHT = "Les agents Wazuh s'enregistrent auprès du manager sur 1515/tcp"
ENROLL_WRONG_FIX = "L'enregistrement des agents Wazuh se fait sur 1514/tcp, pas 1515/tcp"


def enrollment_responder(arbiter_picks_original=True, author_caves=False):
    """Reproduit la mission réelle M6957e920cf77 : auteur juste, vérificateur faux."""
    def responder(purpose, req):
        agent = req.meta.get("agent_id")
        if purpose == "respond" and agent == "cyber-expert":
            return {"position": "Autoriser 1514/tcp (événements) et 1515/tcp (enregistrement).", "analysis": "…",
                    "confidence": 0.8, "findings": [ENROLL_RIGHT], "questions": [], "challenges": [],
                    "agreements": [], "actions": [], "references": ["documentation.wazuh.com"]}
        if purpose == "verify":
            return base_report(verdicts(req, lambda cid, a, t: (
                ("incorrect", "Selon la documentation, l'enregistrement utilise 1514/tcp.", ENROLL_WRONG_FIX)
                if "1515" in t and "enregistrent" in t else ("verified", OK_EVIDENCE, ""))))
        if purpose == "arbitrate":
            orig = req.meta["original"]
            content = req.messages[0]["content"]
            assert "1515/tcp" in content and "1514/tcp, pas 1515" in content
            assert "vérificateur" not in content.split("POINTS À TRANCHER")[1]  # aveugle
            pick = (lambda o: o) if arbiter_picks_original else (lambda o: "B" if o == "A" else "A")
            return {"items": [{"id": x, "choice": pick(o), "evidence": "authd écoute sur 1515/tcp."}
                              for x, o in orig.items()]}
        if purpose == "correct" and author_caves:
            return {"position": "Autoriser uniquement 1514/tcp.", "analysis": "…", "confidence": 0.7,
                    "findings": ["Enregistrement sur 1514/tcp"], "questions": [], "challenges": [],
                    "agreements": [], "actions": [], "references": []}
        return None
    return responder


def test_blind_arbitration_overturns_wrong_objection(owner):
    c = make_container(enrollment_responder(arbiter_picks_original=True))
    mid, out, m = run(c, owner, agents=("cyber-expert",), mode="single")
    v = m["result"]["verification"]
    claim = next(cl for cl in v["final_claims"] if cl["text"] == ENROLL_RIGHT)
    assert claim["status"] == "contested"
    assert any("NON confirmée par l'arbitrage aveugle" in n for n in claim["notes"])
    assert v["rounds"][0]["arbitration"][0]["outcome"] == "original"
    # aucune correction imposée à l'auteur : sa position juste est conservée
    assert not [x for x in c.bus.history(mid) if x["type"] == "correction_request"]
    assert calls(c, "correct") == []
    purposes = [p for p, _ in c.router.providers["mock"].calls]
    assert purposes.index("arbitrate") > purposes.index("verify") and "synthesize" in purposes
    hist = [x for x in c.bus.history(mid) if not (x["payload"] or {}).get("final_check")]
    types = [x["type"] for x in hist]
    assert types.count("verify") == 2 and types.count("verification") == 2  # vérification + arbitrage


def test_confirmed_objection_still_corrects_and_manager_must_arbitrate(owner):
    c = make_container(enrollment_responder(arbiter_picks_original=False, author_caves=True))
    mid, out, m = run(c, owner, agents=("cyber-expert",), mode="single")
    v = m["result"]["verification"]
    assert v["rounds"][0]["arbitration"][0]["outcome"] == "correction"
    assert v["corrections"][0]["status"] == "revised"
    # position changée après objection : plus de raccourci « single », le Manager arbitre
    synth = calls(c, "synthesize")
    assert synth and "arbitre explicitement" in synth[-1].messages[0]["content"]
    assert "nouvelle position" in synth[-1].messages[0]["content"]


def test_author_can_refute_objection(owner):
    base = enrollment_responder(arbiter_picks_original=False)

    def responder(purpose, req):
        if purpose == "correct":
            assert "PEUT SE TROMPER" in req.messages[0]["content"]
            return {"position": "Autoriser 1514/tcp (événements) et 1515/tcp (enregistrement).", "analysis": "…",
                    "confidence": 0.8, "findings": [ENROLL_RIGHT], "questions": [],
                    "challenges": [{"target": "verifier", "point": "authd écoute sur 1515/tcp (doc Wazuh).",
                                    "severity": "major"}],
                    "agreements": [], "actions": [], "references": []}
        return base(purpose, req)

    c = make_container(responder)
    _, out, m = run(c, owner, agents=("cyber-expert",), mode="single")
    co = m["result"]["verification"]["corrections"][0]
    assert co["status"] == "maintained" and "1515" in co["rebuttal"]


# 5. Vérification qui échoue -------------------------------------------------------------------------
@pytest.mark.parametrize("failure", ["invalid_json", "provider_error"])
def test_verification_failure_is_reported_not_hidden(owner, failure):
    def responder(purpose, req):
        if purpose == "verify":
            if failure == "provider_error":
                raise ProviderError("modèle du vérificateur indisponible")
            return "Je ne peux pas répondre en JSON."
        return None

    c = make_container(responder)
    mid, out, m = run(c, owner)
    v = m["result"]["verification"]
    assert m["status"] == "completed"  # la mission continue, mais sans prétendre être vérifiée
    assert v["status"] == "failed" and v["verdict"] == "non vérifié"
    assert out["synthesis"]["confidence"] <= 0.7
    assert any("en échec" in u for u in out["synthesis"]["uncertainties"])
    assert "EN ÉCHEC" in m["report"]


# 6. Vérification qui expire -------------------------------------------------------------------------
def test_verification_timeout(owner):
    def responder(purpose, req):
        if purpose == "verify":
            time.sleep(1.0)
        return None

    c = make_container(responder)
    c.consultation.verification.timeout_s = 0.2
    mid, out, m = run(c, owner)
    v = m["result"]["verification"]
    assert v["status"] == "timeout" and "délai" in v["reason"]
    assert any("expirée" in u for u in out["synthesis"]["uncertainties"])
    assert "EXPIRÉE" in m["report"]
    types = [x["type"] for x in c.bus.history(mid)]
    assert "verification" in types  # l'expiration elle-même est tracée


# 7. Le Manager reçoit un rapport négatif et doit le traiter ------------------------------------------
def test_manager_receives_negative_report_and_cannot_ignore_it(owner):
    base = wazuh_responder(fix_on_correct=False)

    def responder(purpose, req):
        if purpose == "synthesize":
            # le Manager « oublie » de traiter l'affirmation incorrecte
            return {"summary": "Tout va bien.", "consolidated_findings": [WAZUH_WRONG], "contradictions": [],
                    "arbitration": "", "recommendations": [], "uncertainties": [], "confidence": 0.95,
                    "second_consultation": [], "verification_disposition": []}
        return base(purpose, req)

    c = make_container(responder)
    mid, out, m = run(c, owner)
    synth_req = calls(c, "synthesize")[-1]
    content = synth_req.messages[0]["content"]
    assert "RAPPORT DE VÉRIFICATION INDÉPENDANTE" in content and "INCORRECTE" in content and "12200" in content
    assert synth_req.meta["unverified_claims"]
    syn = out["synthesis"]
    assert syn["confidence"] <= 0.6  # garde-fou : erreur non traitée
    assert any("[Vérification]" in u and "12200" in u for u in syn["uncertainties"])
    assert any(d["justification"].startswith("non traitée") for d in syn["verification_disposition"])


def test_manager_rejecting_verifier_is_visible(owner):
    base = wazuh_responder(fix_on_correct=False)

    def responder(purpose, req):
        if purpose == "synthesize":
            ids = req.meta["unverified_claims"]
            return {"summary": "x", "consolidated_findings": [], "contradictions": [], "arbitration": "",
                    "recommendations": [], "uncertainties": [], "confidence": 0.9, "second_consultation": [],
                    "verification_disposition": [{"claim_id": i, "decision": "rejected",
                                                  "justification": "Je maintiens."} for i in ids]}
        return base(purpose, req)

    c = make_container(responder)
    _, out, m = run(c, owner)
    assert out["synthesis"]["confidence"] <= 0.6
    assert any(x.startswith("Désaccord Manager / vérificateur") for x in out["synthesis"]["contradictions"])
    assert "maintenue contre l'avis du vérificateur" in m["report"]


# Indépendance du contexte ---------------------------------------------------------------------------
def test_verifier_context_is_isolated_and_anonymized(owner):
    c = make_container()
    c.memory.add("collective", "knowledge", "Wazuh lab : ports officiels 1514 1515 55000 MARQUEVALIDE",
                 title="Wazuh lab ports", validated=True)
    c.memory.add("collective", "mission_report", "Wazuh lab ports 12200 MARQUENONVALIDE",
                 title="Wazuh lab ports", validated=False)
    mid, _, m = run(c, owner, request="Audit des ports Wazuh du lab")
    req = calls(c, "verify")[0]
    content = req.messages[0]["content"]
    assert "Analyste A" in content and "Analyste B" in content
    assert "network-expert" not in content and "cyber-expert" not in content  # anonymisé
    assert "confiance" not in content.lower() and "Plan :" not in content  # ni scores, ni plan
    assert "MARQUEVALIDE" in content and "MARQUENONVALIDE" not in content  # référentiel validé seul
    assert req.json_schema is VERIFICATION_SCHEMA
    assert "Collègues joignables" not in req.system  # aucun protocole d'agent consultant
    assert "FRANÇAIS" in req.system  # rapport rédigé en français
    respond = calls(c, "respond")[0]
    assert "en français" in respond.system
    assert req.meta["agent_id"] == "verifier"


def test_model_diversity_verifier_and_arbiter_use_other_models(owner):
    """prefer : vérificateur ≠ modèle des auteurs, arbitre ≠ modèle du vérificateur."""
    from aiorg.routing.providers.base import LLMResult

    class Named(MockProvider):
        def __init__(self, responder):
            super().__init__(responder)

        def generate(self, model, req):
            r = super().generate(model, req)
            return LLMResult(text=r.text, provider="ollama", model=model, tokens_in=1, tokens_out=1)

    resp = enrollment_responder(arbiter_picks_original=True)
    prov = Named(resp)
    c = make_container(providers={"ollama": prov})
    c.router.cfg["profiles"]["analysis"]["chain"] = ["ollama/qwen3:30b-a3b"]
    c.router.cfg["profiles"]["verification"]["chain"] = ["ollama/qwen3:30b-a3b", "ollama/gemma3:12b"]
    c.consultation.verification.model_diversity = "prefer"
    mid, _, m = run(c, owner, agents=("cyber-expert",), mode="single")
    used = {(p, r.meta.get("agent_id")): None for p, r in prov.calls}
    msgs = {x["type"] + ("-arb" if (x["payload"] or {}).get("kind") == "arbitration" else ""): x["model"]
            for x in c.bus.history(mid) if x["type"] in ("response", "verification")}
    assert msgs["response"] == "ollama/qwen3:30b-a3b"
    assert msgs["verification"] == "ollama/gemma3:12b"        # vérificateur : autre famille
    assert msgs["verification-arb"] == "ollama/qwen3:30b-a3b"  # arbitre : autre modèle que le vérificateur
    v = m["result"]["verification"]
    assert v["same_model_as_authors"] is False and used


def test_model_diversity_preference_in_router():
    from aiorg.routing.router import ModelRouter

    a, b = MockProvider(), MockProvider()
    router = ModelRouter({"profiles": {"verification": {"chain": ["a/m1", "b/m2"]}}}, {"a": a, "b": b})
    from aiorg.routing.providers.base import LLMRequest

    router.generate(LLMRequest(system="s", messages=[{"role": "user", "content": "x"}]), "verification",
                    prefer_not={"a/m1"})
    assert len(b.calls) == 1 and not a.calls
    router.generate(LLMRequest(system="s", messages=[{"role": "user", "content": "x"}]), "verification")
    assert len(a.calls) == 1


# 10. Permissions du vérificateur ------------------------------------------------------------------------
def test_verifier_permissions_are_analysis_only(owner):
    c = make_container()
    spec = c.registry.get("verifier")
    assert spec and spec.permissions == ["memory.read"] and spec.model_profile == "verification"
    with pytest.raises(PermissionDenied):
        c.registry.set_permissions("verifier", ["memory.read", "exec.lab"], owner)
    assert any(e["event"] == "agent.permissions.forbidden" for e in c.audit.tail(5))
    assert c.registry.get("verifier").permissions == ["memory.read"]
    # jamais planifiable ni consultable comme spécialiste
    assert "verifier" not in {s.id for s in c.registry.specialists()}
    assert "introuvable" in c.commands.handle("/consult verifier vérifie ceci", owner).text
    with pytest.raises(Exception):
        c.registry.delete("verifier", owner)


def test_verifier_output_cannot_create_actions_or_approve(owner):
    def responder(purpose, req):
        if purpose == "verify":
            out = base_report(verdicts(req, lambda cid, a, t: ("verified", OK_EVIDENCE, "")))
            out["actions"] = [{"type": "exec.command", "description": "rm -rf /", "command": "rm -rf /",
                               "target": "lab", "justification": "x"}]
            return out
        return None

    c = make_container(responder)
    mid, out, m = run(c, owner, agents=("network-expert",), mode="single")
    assert c.approvals.list("pending") == []
    assert not [x for x in c.bus.history(mid) if x["type"] == "action_proposal" and x["sender"] == "verifier"]
    # même avec une approbation en attente, l'agent vérificateur ne peut pas approuver
    c2 = make_container()
    spec = c2.registry.get("cyber-expert")
    c2.registry.set_permissions("cyber-expert", spec.permissions + ["offensive.lab"], owner)
    r = c2.commands.handle("Fais débattre trois spécialistes sur l'exposition SSH du lab", owner)
    pend = c2.approvals.list("pending")
    assert pend
    with pytest.raises(Exception):
        c2.approvals.approve(pend[0]["id"], Actor.agent("verifier"), pend[0]["code"])
    assert c2.approvals.get(pend[0]["id"])["status"] == "pending"


# 11. Traçabilité ---------------------------------------------------------------------------------------
def test_verification_traceability(owner):
    c = make_container(wazuh_responder())
    mid, out, m = run(c, owner)
    hist = c.bus.history(mid)
    vreq = [x for x in hist if x["type"] == "verify" and not x["payload"].get("arbitration")
            and not x["payload"].get("final_check")]
    vres = [x for x in hist if x["type"] == "verification" and x["payload"].get("kind") != "arbitration"
            and not x["payload"].get("final_check")]
    assert len(vreq) == 2 and len(vres) == 2  # tour 1 + revérification
    fin = [x for x in hist if x["type"] == "verify" and x["payload"].get("final_check")]
    assert len(fin) == 1  # contrôle de cohérence de la synthèse
    arb = [x for x in hist if x["type"] == "verification" and x["payload"].get("kind") == "arbitration"]
    assert len(arb) == 1 and arb[0]["payload"]["arbitration"][0]["outcome"] == "correction"
    assert vreq[0]["sender"] == "manager" and vreq[0]["recipient"] == "verifier"
    assert vres[0]["in_reply_to"] == vreq[0]["id"] and vres[0]["model"] == "mock/mock-model"
    assert vreq[0]["payload"]["labels"] and vreq[0]["payload"]["claims"]
    assert vres[0]["payload"]["claims"]
    decisions = [x for x in hist if x["type"] == "decision" and x["payload"]
                 and ("verification_decision" in x["payload"] or "verification_disposition" in x["payload"])]
    assert len(decisions) == 2
    audit = [e for e in c.audit.tail(30) if e["event"] == "verification.completed"]
    assert audit and audit[0]["details"]["mission_id"] == mid and audit[0]["actor"] == "agent:verifier"
    assert audit[0]["details"]["corrections"] == [{"agent_id": "network-expert", "status": "revised"}]
    assert c.audit.verify() == (True, None)


def test_verification_disabled_is_reported(owner):
    c = make_container()
    with pytest.raises(Exception):  # agent système : désactivation par la configuration uniquement
        c.registry.set_enabled("verifier", False, owner)
    c.consultation.verification.enabled = False
    _, out, m = run(c, owner)
    assert m["result"]["verification"]["status"] == "disabled"
    assert any("non effectuée" in u for u in out["synthesis"]["uncertainties"])


def test_truncated_specialist_json_is_salvaged_not_used_raw():
    # mission réelle Me9304a9f797c : réponse coupée à 4096 tokens => JSON brut pris pour la position
    from aiorg.agents.runtime import salvage_agent_json

    raw = ('{\n"position": "Autoriser 1514/tcp et 1515/tcp ; la doc \\"interne\\" est fausse.",\n'
           '"analysis": "1. Documentation erronée",\n"confidence": 0.8,\n'
           '"findings": ["1514/tcp : événements", "1515/tcp : enregistrement", "SSH utilise son pro')
    d = salvage_agent_json(raw)
    assert d["position"].startswith("Autoriser 1514/tcp") and '"interne"' in d["position"]
    assert d["findings"] == ["1514/tcp : événements", "1515/tcp : enregistrement"]
    assert d["confidence"] == "0.8" and "tronquée" in d["analysis"]
    assert salvage_agent_json("réflexion sans JSON") is None


def test_empty_correction_keeps_previous_position(owner):
    base = wazuh_responder()

    def responder(purpose, req):
        if purpose == "correct":
            return ""  # budget entièrement consommé par la réflexion : contenu vide
        return base(purpose, req)

    c = make_container(responder)
    _, _, m = run(c, owner)
    v = m["result"]["verification"]
    assert v["corrections"][0]["status"] == "failed"
    assert any("12200" in cl["text"] for cl in v["final_claims"])  # position précédente conservée


def test_error_after_verification_is_caught(owner):
    """Mission réelle M7cc0071c546d : une seconde consultation introduit « 1515 réservé à l'API »,
    la synthèse finale en déduit « autoriser uniquement 1514 ». Les deux sont désormais contrôlés."""
    state = {"synth": 0}

    def responder(purpose, req):
        content = req.messages[0]["content"] if req.messages else ""
        if purpose == "respond" and "Seconde consultation" in content:
            return {"position": "Le port 1515/tcp est réservé à l'API Wazuh.", "analysis": "…", "confidence": 0.9,
                    "findings": [], "questions": [], "challenges": [], "agreements": [], "actions": [],
                    "references": []}
        if purpose == "respond":
            return {"position": "Autoriser 1514/tcp (événements) et 1515/tcp (enregistrement).", "analysis": "…",
                    "confidence": 0.8, "findings": [], "questions": [], "challenges": [], "agreements": [],
                    "actions": [], "references": []}
        if purpose == "verify":
            def rule(cid, a, t):
                if "réservé à l'API" in t or "uniquement 1514" in t:
                    return "incorrect", "1515/tcp sert à l'enregistrement des agents.", "1515/tcp : enregistrement ; API : 55000/tcp"
                return "verified", OK_EVIDENCE, ""
            return base_report(verdicts(req, rule))
        if purpose == "synthesize":
            state["synth"] += 1
            second = [{"agent_id": "cyber-expert", "question": "Quel est le rôle de 1515 ?"}] if state["synth"] == 1 else []
            return {"summary": "Autoriser uniquement 1514/tcp ; 1515/tcp est réservé à l'API.",
                    "consolidated_findings": ["Autoriser uniquement 1514/tcp entre agents et manager"],
                    "contradictions": [], "arbitration": "", "recommendations": [], "uncertainties": [],
                    "confidence": 0.95, "second_consultation": second, "verification_disposition": []}
        return None

    c = make_container(responder)
    mid, out, m = run(c, owner, agents=("cyber-expert",), mode="consult")
    v = m["result"]["verification"]
    # 1. la réponse de seconde consultation a été revérifiée (tour dédié)
    assert any("réservé à l'API" in cl["text"] for r in v["rounds"][1:] for cl in r["claims"])
    assert "non revérifiées" not in v["reason"]
    # 2. la synthèse finale a été contrôlée et son erreur signalée
    fc = v["final_check"]
    assert fc and fc["status"] == "completed"
    assert any(cl["status"] == "incorrect" and "uniquement 1514" in cl["text"] for cl in fc["claims"])
    syn = out["synthesis"]
    assert any(u.startswith("[Contrôle final]") and "uniquement 1514" in u for u in syn["uncertainties"])
    assert syn["confidence"] <= 0.6 and v["verdict"] == "négatif"
    assert "Contrôle de cohérence de la synthèse" in m["report"]
    # le vérificateur a reçu les constats établis, sans être invité à les recopier
    final_req = [r for p, r in c.router.providers["mock"].calls if p == "verify"][-1]
    # seules les affirmations vérifiées servent de référence, jamais les corrections du vérificateur
    # (ici toutes les affirmations restantes de l'auteur sont fausses : aucune référence fournie)
    assert "jugée INCORRECTE" not in final_req.messages[0]["content"]
    assert "API : 55000/tcp" not in final_req.messages[0]["content"]
    tr_types = [e["type"] for e in __import__("aiorg.ui.trace", fromlist=["build_trace"]).build_trace(c, mid)["events"]]
    assert "final_check" in tr_types


def test_reference_command_feeds_verifier(owner):
    c = make_container()
    fact = ("Wazuh : les agents envoient leurs événements au manager sur 1514/tcp et s'enregistrent sur "
            "1515/tcp ; l'API REST écoute sur 55000/tcp (documentation officielle Wazuh).")
    r = c.commands.handle(f"/reference {fact}", owner)
    assert "Ajouté au référentiel validé" in r.text
    assert "1515/tcp" in c.commands.handle("/reference", owner).text
    assert "Refusé" in c.commands.handle(f"/reference {fact}", Actor.agent("verifier")).text
    assert any(e["event"] == "memory.reference.added" for e in c.audit.tail(5))
    run(c, owner, request="Sur quels ports les agents Wazuh envoient leurs événements et s'enregistrent auprès du manager ?")
    content = calls(c, "verify")[0].messages[0]["content"]
    ref = content.split("RÉFÉRENTIEL VALIDÉ PAR LE PROPRIÉTAIRE")[1]
    assert "s'enregistrent sur 1515/tcp" in ref


def test_port_extraction_and_exclusive_omissions():
    from aiorg.manager.verification import ports_in
    assert ports_in("autoriser uniquement TCP 1514/1515 entre agents") == {"1514", "1515"}
    assert ports_in("erreur (12200/tcp au lieu de 1515/tcp), ports 1514 et 1515") == {"12200", "1514", "1515"}
    assert ports_in("NIST SP 800-41, TLS 1.3, CIS Control 1.3") == set()
    c = make_container()
    eng = c.consultation.verification
    eng._last_refs = ["Wazuh : les agents envoient leurs événements au manager sur 1514/tcp, s'enregistrent "
                      "sur 1515/tcp (authd) ; l'API REST écoute sur 55000/tcp (documentation officielle Wazuh).",
                      "Le manager reçoit les journaux syslog sur 514/udp. Les agents utilisent 1514/tcp."]
    assert eng.exclusive_omissions("Autoriser uniquement TCP 1515 entre agents et manager") == {"1514"}
    assert eng.exclusive_omissions("Autoriser uniquement TCP 1514/1515 entre agents et manager") == set()
    assert eng.exclusive_omissions("Autoriser TCP 1515 entre agents et manager") == set()  # non exclusive
    assert eng.exclusive_omissions("Seul le port 55000/tcp sert à l'API REST") == set()


def m7d7_responder():
    """Reproduit la mission réelle M7d7bce9b0f97 (référentiel renseigné) : réponse d'origine juste
    (1514/1515), correction demandée sur un autre point (ICMP), révision qui retire 1514 en silence,
    vérificateur qui valide « uniquement 1515 » malgré le référentiel."""
    def responder(purpose, req):
        agent = req.meta.get("agent_id")
        if purpose == "respond" and agent == "cyber-expert":
            return {"position": "Autoriser uniquement TCP 1514/1515 entre agents et manager, désactiver ICMP.",
                    "analysis": "…", "confidence": 0.95, "findings": ["Désactiver ICMP selon CIS"],
                    "questions": [], "challenges": [], "agreements": [], "actions": [], "references": []}
        if purpose == "correct":
            return {"position": "Autoriser uniquement TCP 1515 entre agents et manager, désactiver ICMP "
                                "(recommandation).", "analysis": "…", "confidence": 0.95,
                    "findings": ["Désactiver ICMP : recommandation CIS"], "questions": [], "challenges": [],
                    "agreements": [], "actions": [], "references": []}
        if purpose == "verify":
            def rule(cid, analyst, text):
                if "ICMP" in text and "1514" in text:
                    return "contested", "Justification ICMP imprécise.", "Préciser si l'ICMP est une exigence."
                return "verified", OK_EVIDENCE, ""
            return base_report(verdicts(req, rule))
        return None
    return responder


def test_exclusive_claim_contradicting_reference_and_correction_drift(owner):
    c = make_container(m7d7_responder())
    c.commands.handle("/reference Wazuh : les agents envoient leurs événements au manager sur 1514/tcp, "
                      "s'enregistrent sur 1515/tcp (authd) ; l'API REST écoute sur 55000/tcp.", owner)
    _, out, m = run(c, owner, agents=("cyber-expert",), mode="single",
                    request="Sur quels ports les agents Wazuh envoient leurs événements et s'enregistrent auprès "
                            "du manager ? Propose les règles de pare-feu.")
    v = m["result"]["verification"]
    # dérive de correction : 1514 retiré alors que la demande ne portait que sur l'ICMP
    co = v["corrections"][0]
    assert co["status"] == "revised" and co["dropped"] == ["1514"]
    # le vérificateur « valide » uniquement 1515 : le garde-fou le ramène à contestée (référentiel)
    r2 = v["rounds"][1]
    only = next(cl for cl in r2["claims"] if "uniquement TCP 1515" in cl["text"])
    assert only["status"] == "contested" and "1514" in only["correction"]
    assert "55000" not in only["correction"]  # l'API REST est une autre proposition du référentiel (mission Mc4a5b2b16a9c)
    prompt = calls(c, "verify")[0].messages[0]["content"]
    assert prompt.count("s'enregistrent sur 1515/tcp") == 1  # fait /reference non dupliqué (titre = contenu)
    assert any("exclusivité contredite par le référentiel" in g for g in r2["guards"])
    # le Manager le reçoit, ne peut l'ignorer, et la confiance est plafonnée
    synth = calls(c, "synthesize")[0].messages[0]["content"]
    assert "retire le(s) port(s) 1514" in synth
    s = out["synthesis"]
    assert s["confidence"] <= 0.75
    assert any("retire 1514" in u for u in s["uncertainties"])
    assert "port(s) retiré(s) sans demande : 1514" in m["report"]


def test_fallback_synthesis_confidence_is_capped(owner):
    # mission réelle Meee51acd0091 : synthèse expirée, repli sans modèle affiché à 0,95
    def responder(purpose, req):
        if purpose == "synthesize":
            return "sortie tronquée sans JSON"
        if purpose == "respond":
            out = MockProvider()._respond(req)
            out["confidence"] = 0.95
            return out
        return None

    c = make_container(responder)
    _, out, m = run(c, owner)
    syn = out["synthesis"]
    assert syn["summary"].startswith("Synthèse automatique") and syn["confidence"] <= 0.5


def test_budget_exhaustion_before_verification_is_reported(owner):
    c = make_container()
    c.manager.limits.max_llm_calls = 2
    _, out, m = run(c, owner)
    assert m["status"] == "partial"
    v = m["result"]["verification"]
    assert v["status"] == "skipped" and "interrompue" in v["reason"]
