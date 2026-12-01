"""Disponibilité des machines virtuelles du laboratoire (Wazuh, OPNsense, Kali…).

Principes :
  - aucune VM n'est réputée opérationnelle : une machine est « disponible » uniquement si une
    sonde TCP vers l'un de ses ports répond MAINTENANT ;
  - hôte non renseigné ⇒ état « inconnu », traité comme indisponible ;
  - la sonde est une simple ouverture de connexion TCP (aucune commande, aucun paquet applicatif) ;
  - ce module ne démarre, n'arrête ni ne modifie JAMAIS une VM.

Configuration : config/lab.yaml (surcharge locale config/local/lab.yaml pour les adresses réelles).
"""
from __future__ import annotations

import logging
import re
import socket
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable

log = logging.getLogger("aiorg.lab")

STATE_FR = {"up": "joignable", "down": "éteinte ou injoignable", "unknown": "état inconnu (hôte non configuré)"}


def tcp_probe(host: str, port: int, timeout: float) -> bool:
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


class LabMonitor:
    def __init__(self, cfg: dict[str, Any] | None = None,
                 prober: Callable[[str, int, float], bool] | None = None):
        cfg = cfg or {}
        self.timeout = float(cfg.get("probe_timeout_s", 1.5))
        self.cache_ttl = float(cfg.get("cache_ttl_s", 20))
        self.machines: dict[str, dict[str, Any]] = {}
        for mid, m in (cfg.get("machines") or {}).items():
            m = dict(m or {})
            m.setdefault("name", mid)
            m["host"] = str(m.get("host") or "").strip()
            m["ports"] = [int(p) for p in m.get("ports") or []]
            m["keywords"] = [str(k).lower() for k in m.get("keywords") or [mid]]
            self.machines[mid] = m
        self.prober = prober or tcp_probe
        self._cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self._lock = threading.Lock()

    # -- dépendances -----------------------------------------------------------------------
    def dependencies(self, *texts: str) -> list[str]:
        """Machines citées par un texte (mot-clé ou adresse configurée)."""
        blob = " ".join(t for t in texts if t).lower()
        out = []
        for mid, m in self.machines.items():
            hit = any(re.search(rf"(?<![\w-]){re.escape(k)}(?![\w-])", blob) for k in m["keywords"])
            if not hit and m["host"]:
                hit = re.search(rf"(?<![\w.]){re.escape(m['host'].lower())}(?![\w.])", blob) is not None
            if hit:
                out.append(mid)
        return out

    # -- état ---------------------------------------------------------------------------------
    def check_one(self, mid: str, fresh: bool = False) -> dict[str, Any]:
        m = self.machines.get(mid)
        if m is None:
            return {"id": mid, "name": mid, "state": "unknown", "detail": "machine non déclarée dans config/lab.yaml"}
        now = time.monotonic()
        with self._lock:
            hit = self._cache.get(mid)
            if hit and not fresh and now - hit[0] < self.cache_ttl:
                return hit[1]
        if not m["host"] or not m["ports"]:
            res = {"state": "unknown", "detail": "hôte ou ports non renseignés (config/local/lab.yaml)"}
        else:
            open_ports = [p for p in m["ports"] if self.prober(m["host"], p, self.timeout)]
            res = ({"state": "up", "detail": f"{m['host']} : port(s) {', '.join(map(str, open_ports))} joignable(s)"}
                   if open_ports else
                   {"state": "down", "detail": f"{m['host']} : aucun des ports {', '.join(map(str, m['ports']))} "
                                               f"ne répond ({self.timeout:.1f} s)"})
        res = {"id": mid, "name": m["name"], **res,
               "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        with self._lock:
            self._cache[mid] = (now, res)
        return res

    def check(self, ids: list[str], fresh: bool = False) -> dict[str, dict[str, Any]]:
        return {mid: self.check_one(mid, fresh) for mid in ids}

    def status_all(self, fresh: bool = False) -> dict[str, dict[str, Any]]:
        return self.check(list(self.machines), fresh)

    @staticmethod
    def unavailable(states: dict[str, dict[str, Any]]) -> list[str]:
        return [mid for mid, s in states.items() if s.get("state") != "up"]

    def assess(self, *texts: str, fresh: bool = False) -> dict[str, Any]:
        """Évaluation de l'environnement requis par un texte (demande, action)."""
        deps = self.dependencies(*texts)
        states = self.check(deps, fresh) if deps else {}
        down = self.unavailable(states)
        return {"dependencies": deps, "states": states, "unavailable": down,
                "available": not down, "validated_real": bool(deps) and not down}

    @staticmethod
    def describe(assessment: dict[str, Any]) -> str:
        if not assessment.get("dependencies"):
            return "aucune VM du laboratoire concernée"
        return " ; ".join(f"{s['name']} : {STATE_FR.get(s['state'], s['state'])}"
                          for s in assessment["states"].values())
