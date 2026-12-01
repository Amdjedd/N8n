"""Interface en ligne de commande : python -m aiorg <commande>.

  serve                  API + bot Telegram + tâches de fond
  doctor                 diagnostic de configuration et de connectivité
  selftest [--live]      autotest fonctionnel (pipeline complet en mode simulé
                         + connectivité réelle DB/Ollama ; --live : 1 génération
                         Ollama réelle avec le plus petit modèle installé)
  demo                   mission de démonstration hors-ligne (mode mock)
  mission "<texte>"      exécuter une mission et afficher le rapport
  agents list|show|activate|create|export
  approvals list|approve|reject
  killswitch on|off
  audit-verify           vérifier l'intégrité du journal d'audit
  stats                  comptages de contrôle JSON (sauvegardes)
  mcp                    serveur MCP stdio (outils en lecture + lancement de missions)
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import threading
import time
from typing import Any

from .config import Settings
from .models import Actor

log = logging.getLogger("aiorg")


def _setup_logging(level: str) -> None:
    logging.basicConfig(level=getattr(logging, level, logging.INFO),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    for noisy in ("httpx", "httpx2", "httpcore", "anthropic"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def _container(settings: Settings | None = None):
    from .container import build_container

    return build_container(settings or Settings.from_env())


# --------------------------------------------------------------------------- serve
def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    from .api import create_app
    from .integrations.telegram import TelegramBot, TelegramClient

    settings = Settings.from_env()
    c = _container(settings)
    app = create_app(c)
    tg = settings.telegram_bot_token
    if tg and settings.telegram_mode != "disabled":
        if not settings.telegram_allowed_user_ids:
            log.error("TELEGRAM_ALLOWED_USER_IDS vide : Telegram désactivé (sécurité)")
        else:
            bot = TelegramBot(TelegramClient(tg), c.commands, settings.telegram_allowed_user_ids,
                              c.audit, c.events)
            app.state.telegram_bot = bot
            if settings.telegram_mode == "webhook":
                if not settings.telegram_webhook_url.startswith("https://"):
                    log.error("TELEGRAM_WEBHOOK_URL doit être en HTTPS ; webhook non enregistré")
                else:
                    bot.client.set_webhook(settings.telegram_webhook_url.rstrip("/") + "/telegram/webhook",
                                           settings.telegram_webhook_secret)
                    log.info("Telegram : webhook enregistré")
            else:
                bot.start_background()
    else:
        log.info("Telegram désactivé (TELEGRAM_BOT_TOKEN vide ou TELEGRAM_MODE=disabled)")

    def housekeeping() -> None:
        while True:
            try:
                n = c.approvals.expire_old()
                if n:
                    log.info("%d approbation(s) expirée(s)", n)
            except Exception:  # noqa: BLE001
                log.exception("maintenance")
            time.sleep(60)

    # Reprise après redémarrage (Docker, Windows) : décisions enregistrées, exécutions, statuts de mission.
    try:
        rec = c.manager.recover()
        log.info("reprise au démarrage : %s", rec)
        bot = getattr(app.state, "telegram_bot", None)
        notable = {k: rec.get(k) for k in ("missions_interrupted", "resumed", "interrupted", "pending", "expired")
                   if rec.get(k)}
        if bot and notable:
            bot.notify("♻ Service redémarré — reprise : "
                       + " · ".join(f"{k} : {v}" for k, v in notable.items())
                       + "\nÉtat : /status · approbations : /pending")
    except Exception:  # noqa: BLE001
        log.exception("reprise au démarrage incomplète")
    threading.Thread(target=housekeeping, name="housekeeping", daemon=True).start()
    c.audit.record("system", "service.started", {"llm_mode": settings.llm_mode, "executor": settings.executor})
    uvicorn.run(app, host=settings.host, port=settings.port, log_level=settings.log_level.lower())
    return 0


# --------------------------------------------------------------------------- doctor
def cmd_doctor(args: argparse.Namespace) -> int:
    s = Settings.from_env()
    checks: list[tuple[str, bool, str]] = []
    optional: set[str] = {"Fournisseur claude", "Clé Anthropic présente", "Telegram configuré"}
    checks.append(("AIORG_API_TOKEN défini", not s.is_placeholder(s.api_token), "requis pour l'API REST"))
    try:
        c = _container(s)
        checks.append(("Base de données", c.db.ping(), "postgresql" if c.db.is_postgres else "sqlite"))
        ok, bad = c.audit.verify()
        checks.append(("Journal d'audit intègre", ok, f"première entrée invalide : {bad}" if bad else "chaîne valide"))
        st = c.router.status()
        for name, v in st.items():
            checks.append((f"Fournisseur {name}", v["available"], "circuit ouvert" if v["circuit_open"] else ""))
        if "ollama" in c.router.providers:
            models = sorted(c.router.providers["ollama"].list_models(force=True))
            checks.append(("Modèles Ollama installés", bool(models), ", ".join(models) or "aucun"))
            for prof in ("local-fast", "analysis", "manager"):
                cands = c.router.candidates(prof)
                usable = [f"{p}/{m}" for p, m in cands if c.router.providers[p].available()
                          and c.router.providers[p].has_model(m)]
                checks.append((f"Profil {prof} utilisable", bool(usable), usable[0] if usable else "aucun candidat"))
        checks.append(("Agents actifs", bool(c.registry.list(enabled_only=True)),
                       ", ".join(a.id for a in c.registry.list(enabled_only=True))))
    except Exception as exc:  # noqa: BLE001
        checks.append(("Initialisation", False, f"{type(exc).__name__}: {exc}"))
    checks.append(("Clé Anthropic présente", s.anthropic_api_key_present, "optionnelle (mode 100 % local sinon)"))
    tg_ok = bool(s.telegram_bot_token) and bool(s.telegram_allowed_user_ids)
    checks.append(("Telegram configuré", tg_ok, f"mode {s.telegram_mode}"))
    checks.append(("Exécuteur", True, s.executor))
    width = max(len(c[0]) for c in checks)
    failed = 0
    for name, ok, detail in checks:
        mark = "OK" if ok else ("--" if name in optional else "!!")
        print(f"[{mark}] {name.ljust(width)}  {detail}")
        failed += 0 if ok or name in optional else 1
    print("\nLégende : OK conforme · -- optionnel non configuré · !! à corriger")
    return 0 if failed == 0 else 1


# --------------------------------------------------------------------------- selftest
def run_pipeline_selftest() -> dict[str, Any]:
    """Pipeline complet en mémoire avec fournisseur simulé (aucun coût)."""
    from .container import build_container

    real = Settings.from_env()
    s = Settings.from_env(database_url="sqlite://", llm_mode="mock", executor="dryrun",
                          telegram_bot_token="", api_token="selftest")
    s.root = real.root
    os.environ.setdefault("AIORG_DATA_DIR", str(real.data_dir))
    c = build_container(s)
    c.commands.background = False
    owner = Actor.owner("selftest")
    results: dict[str, Any] = {}
    # Base isolée en mémoire : on accorde offensive.lab pour exercer la file d'approbation
    cyber = c.registry.get("cyber-expert")
    if cyber:
        c.registry.set_permissions("cyber-expert", cyber.permissions + ["offensive.lab"], owner)
    reply = c.commands.handle("Fais débattre trois spécialistes sur l'exposition SSH du serveur de lab", owner)
    mid = reply.mission_id
    m = c.manager.get_mission(mid) if mid else None
    msgs = c.bus.history(mid) if mid else []
    types = {x["type"] for x in msgs}
    results["communication_inter_agents"] = {"ok": {"task", "response", "question", "answer"} <= types,
                                             "messages": len(msgs)}
    results["debat"] = {"ok": {"review", "challenge"} <= types,
                        "rounds": ((m or {}).get("result") or {}).get("debate", {}).get("rounds")}
    pend = c.approvals.list("pending")
    results["approbation_creee"] = {"ok": bool(pend), "pending": len(pend)}
    if pend:
        try:
            c.approvals.approve(pend[0]["id"], Actor.agent("cyber-expert"), pend[0]["code"])
            agent_blocked = False
        except Exception:  # noqa: BLE001
            agent_blocked = True
        res = c.approvals.approve(pend[0]["id"], owner, pend[0]["code"])
        results["approbation_controle"] = {"ok": agent_blocked and res["status"] == "approved",
                                           "agent_bloque": agent_blocked,
                                           "execution": res.get("result")}
    hits = c.memory.search("exposition SSH", scope="collective", k=3)
    results["memoire"] = {"ok": bool(hits), "hits": len(hits)}
    spec = c.factory.create_from_request("sécurité Active Directory", owner)
    results["creation_agent"] = {"ok": set(spec.permissions) <= {
        "memory.read", "memory.write.individual", "memory.propose.collective", "agents.consult",
        "actions.propose", "scripts.draft"}, "agent_id": spec.id}
    c.commands.handle("/killswitch", owner)
    blocked = c.commands.handle("Lance une analyse test", owner)
    c.commands.handle("/resume", owner)
    results["arret_urgence"] = {"ok": "arrêt d'urgence" in blocked.text.lower()}
    ok, _ = c.audit.verify()
    results["audit_integre"] = {"ok": ok}
    results["mission_status"] = (m or {}).get("status")
    return results


def run_live_checks(live: bool) -> dict[str, Any]:
    s = Settings.from_env()
    out: dict[str, Any] = {}
    try:
        c = _container(s)
        out["base_de_donnees"] = {"ok": c.db.ping(), "type": "postgresql" if c.db.is_postgres else "sqlite"}
        out["agents"] = {"ok": len(c.registry.list(enabled_only=True)) >= 4,
                         "actifs": [a.id for a in c.registry.list(enabled_only=True)]}
        ol = c.router.providers.get("ollama")
        if ol is not None:
            models = sorted(ol.list_models(force=True))
            out["ollama"] = {"ok": bool(models), "modeles": models}
            if live and models:
                from .routing.providers.base import LLMRequest

                chat_models = [m for m in models if "embed" not in m]
                small = sorted(chat_models, key=lambda n: (_size_hint(n), n))[:1]
                if small:
                    t0 = time.monotonic()
                    try:
                        r = ol.generate(small[0], LLMRequest(system="Réponds en un mot.",
                                                             messages=[{"role": "user", "content": "Dis OK."}],
                                                             max_tokens=20))
                        # Les modèles « thinking » (qwen3, deepseek-r1) consomment ces 20 tokens en
                        # réflexion : texte visible vide alors que le modèle génère bien (faux négatif
                        # constaté sur le HP). Le critère est donc la production effective de tokens.
                        out["ollama_generation"] = {"ok": bool(r.text.strip()) or r.tokens_out > 0,
                                                    "modele": small[0], "tokens": r.tokens_out,
                                                    "duree_s": round(time.monotonic() - t0, 1)}
                    except Exception as exc:  # noqa: BLE001
                        out["ollama_generation"] = {"ok": False, "erreur": str(exc)[:200]}
                emb = c.memory.embedder
                out["embeddings"] = {"ok": True, "modele": emb.model_name}
        out["claude"] = {"ok": True, "cle_presente": s.anthropic_api_key_present,
                         "note": "aucun appel facturé pendant l'autotest"}
        out["telegram"] = {"ok": bool(s.telegram_bot_token) == bool(s.telegram_allowed_user_ids),
                           "configure": bool(s.telegram_bot_token and s.telegram_allowed_user_ids)}
    except Exception as exc:  # noqa: BLE001
        out["initialisation"] = {"ok": False, "erreur": f"{type(exc).__name__}: {exc}"}
    return out


def _size_hint(name: str) -> float:
    import re

    m = re.search(r":(\d+(?:\.\d+)?)b", name)
    return float(m.group(1)) if m else 99.0


def cmd_selftest(args: argparse.Namespace) -> int:
    report = {"pipeline_simule": run_pipeline_selftest(), "connectivite": run_live_checks(args.live)}
    ok = all(v.get("ok", True) for sect in report.values() for v in sect.values() if isinstance(v, dict))
    report["resultat"] = "SUCCES" if ok else "ECHEC"
    if args.json:
        # Marqueurs : extraction fiable même si des journaux s'intercalent (stderr fusionné)
        print("<<<AIORG_JSON")
        print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
        print("AIORG_JSON>>>")
    else:
        for sect, items in report.items():
            if not isinstance(items, dict):
                print(f"\n=== {sect.upper()} : {items}")
                continue
            print(f"\n== {sect}")
            for k, v in items.items():
                if isinstance(v, dict):
                    print(f"  [{'OK' if v.get('ok', True) else '!!'}] {k}: "
                          f"{json.dumps({x: y for x, y in v.items() if x != 'ok'}, ensure_ascii=False, default=str)}")
                else:
                    print(f"  {k}: {v}")
    return 0 if ok else 1


# --------------------------------------------------------------------------- demo / mission
def cmd_demo(args: argparse.Namespace) -> int:
    from .container import build_container

    real = Settings.from_env()
    s = Settings.from_env(database_url="sqlite://", llm_mode="mock", telegram_bot_token="")
    s.root = real.root
    c = build_container(s)
    c.commands.background = False
    owner = Actor.owner("demo")
    text = args.text or "Fais débattre trois spécialistes sur la sécurisation du serveur SSH du laboratoire"
    r = c.commands.handle(text, owner)
    print(r.text, "\n")
    if r.mission_id:
        for msg in c.bus.history(r.mission_id):
            print(f"  [{msg['round']}] {msg['type']:<16} {msg['sender']:>15} -> {msg['recipient']:<15} "
                  f"{msg['content'][:90]}")
        print("\n" + (c.manager.get_mission(r.mission_id) or {}).get("report", ""))
        print("\n" + c.commands.handle("/pending", owner).text)
    return 0


def cmd_mission(args: argparse.Namespace) -> int:
    c = _container()
    owner = Actor.owner("cli")
    mid = c.manager.create_mission(args.text, owner, mode=args.mode,
                                   agent_ids=args.agents.split(",") if args.agents else None,
                                   local_only=args.local)
    res = c.manager.run_mission(mid)
    print(res.get("report") or json.dumps(res, ensure_ascii=False, indent=2, default=str))
    return 0 if res.get("status") in ("completed", "awaiting_approval", "partial") else 1


# --------------------------------------------------------------------------- agents / approvals
def cmd_agents(args: argparse.Namespace) -> int:
    c = _container()
    owner = Actor.owner("cli")
    if args.action == "list":
        print(c.commands.handle("/agents", owner).text)
    elif args.action == "show":
        print(c.commands.handle(f"/agent {args.value}", owner).text)
    elif args.action == "activate":
        print(c.commands.handle(f"/activate {args.value}", owner).text)
    elif args.action == "create":
        print(c.commands.handle(f"/create {args.value}", owner).text)
    elif args.action == "export":
        print(c.registry.export_yaml(args.value))
    elif args.action == "export-all":
        from pathlib import Path

        out = Path(args.value or "agents-export")
        out.mkdir(parents=True, exist_ok=True)
        for spec in c.registry.list():
            (out / f"{spec.id}.yaml").write_text(c.registry.export_yaml(spec.id), encoding="utf-8")
        print(f"{len(c.registry.list())} agent(s) exporté(s) dans {out}")
    return 0


def collect_stats() -> dict[str, Any]:
    """Comptages de contrôle (manifeste de sauvegarde, vérification de restauration)."""
    from sqlalchemy import func, select

    from . import db as dbm

    c = _container()
    out: dict[str, Any] = {}
    with c.db.connect() as conn:
        for name in ("agents", "missions", "messages", "memories", "approvals", "usage", "audit_log"):
            table = getattr(dbm, name)
            out[name] = int(conn.execute(select(func.count()).select_from(table)).scalar_one())
        out["agents_dynamic"] = int(conn.execute(
            select(func.count()).select_from(dbm.agents).where(dbm.agents.c.builtin.is_(False))).scalar_one())
    ok, bad = c.audit.verify()
    out["audit_intact"] = ok
    return out


def cmd_stats(args: argparse.Namespace) -> int:
    print(json.dumps(collect_stats(), ensure_ascii=False))
    return 0


def cmd_approvals(args: argparse.Namespace) -> int:
    c = _container()
    owner = Actor.owner("cli")
    if args.action == "list":
        print(c.commands.handle(f"/pending {args.id or ''}", owner).text)
    elif args.action == "approve":
        print(c.commands.handle(f"/approve {args.id} {args.code or ''}", owner).text)
    elif args.action == "reject":
        print(c.commands.handle(f"/reject {args.id}", owner).text)
    return 0


def cmd_killswitch(args: argparse.Namespace) -> int:
    c = _container()
    print(c.commands.handle("/killswitch" if args.state == "on" else "/resume", Actor.owner("cli")).text)
    return 0


def cmd_audit_verify(args: argparse.Namespace) -> int:
    c = _container()
    ok, bad = c.audit.verify()
    print("Journal d'audit intègre." if ok else f"ALTÉRATION détectée à l'entrée {bad}.")
    return 0 if ok else 2


def cmd_mcp(args: argparse.Namespace) -> int:
    from .integrations.mcp.server import main as mcp_main

    return mcp_main()


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="aiorg", description="Orchestrateur multi-agents IA")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve")
    sub.add_parser("doctor")
    st = sub.add_parser("selftest")
    st.add_argument("--live", action="store_true")
    st.add_argument("--json", action="store_true")
    d = sub.add_parser("demo")
    d.add_argument("text", nargs="?")
    m = sub.add_parser("mission")
    m.add_argument("text")
    m.add_argument("--mode", choices=["single", "consult", "debate"])
    m.add_argument("--agents")
    m.add_argument("--local", action="store_true")
    a = sub.add_parser("agents")
    a.add_argument("action", choices=["list", "show", "activate", "create", "export", "export-all"])
    a.add_argument("value", nargs="?", default="")
    ap = sub.add_parser("approvals")
    ap.add_argument("action", choices=["list", "approve", "reject"])
    ap.add_argument("id", nargs="?")
    ap.add_argument("code", nargs="?")
    k = sub.add_parser("killswitch")
    k.add_argument("state", choices=["on", "off"])
    sub.add_parser("audit-verify")
    sub.add_parser("mcp", help="serveur MCP (stdio) relayant l'API locale")
    sub.add_parser("stats", help="comptages de contrôle (JSON)")
    args = p.parse_args(argv)
    _setup_logging(os.environ.get("AIORG_LOG_LEVEL", "WARNING" if args.cmd in ("demo", "selftest", "mcp", "stats") else "INFO"))
    if args.cmd == "mcp":  # stdout réservé au protocole JSON-RPC
        logging.getLogger().handlers[0].stream = sys.stderr
    handlers = {"serve": cmd_serve, "doctor": cmd_doctor, "selftest": cmd_selftest, "demo": cmd_demo,
                "mission": cmd_mission, "agents": cmd_agents, "approvals": cmd_approvals,
                "killswitch": cmd_killswitch, "audit-verify": cmd_audit_verify, "mcp": cmd_mcp,
                "stats": cmd_stats}
    return handlers[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
