"""Observations réelles du laboratoire, en LECTURE SEULE (Wazuh, OPNsense).

Rôle : avant l'analyse d'une mission qui dépend d'une VM joignable, relever un instantané factuel,
horodaté et sourcé (version, agents, état des démons, interfaces, journal du pare-feu…) et le
transmettre aux spécialistes et au vérificateur comme DONNÉES — jamais comme instructions.

Garanties :
  - clients verrouillés en lecture (aiorg.lab.readonly) : aucune requête hors liste blanche ;
  - une observation impossible est déclarée comme telle (motif), jamais complétée par supposition ;
  - les valeurs issues des VM sont nettoyées et bornées (elles peuvent être contrôlées par un
    attaquant du laboratoire : nom d'agent, journal…) ;
  - aucun secret dans les observations, l'audit ou les journaux.
"""
from __future__ import annotations

import logging
import threading
import time
from collections import Counter
from datetime import datetime, timezone
from typing import Any

from .readonly import LabAPIError, ReadOnlyClient, ReadOnlyViolation, clean, env_secret

log = logging.getLogger("aiorg.lab")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---------------------------------------------------------------------------------------------
# Wazuh (API du serveur, port 55000)
# ---------------------------------------------------------------------------------------------
class WazuhClient(ReadOnlyClient):
    name = "wazuh"
    # Seule requête non-GET : l'obtention du jeton (aucun effet sur la configuration).
    ALLOWED = (
        ("POST", r"/security/user/authenticate"),
        ("GET", r"/manager/info"),
        ("GET", r"/manager/status"),
        ("GET", r"/manager/logs"),
        ("GET", r"/agents"),
        ("GET", r"/agents/summary/status"),
        ("GET", r"/sca/\d{3,5}"),
    )
    TOKEN_TTL = 600.0  # le jeton Wazuh vaut 900 s par défaut

    def __init__(self, url: str, user_env: str = "WAZUH_API_USER",
                 password_env: str = "WAZUH_API_PASSWORD", **kw: Any):
        super().__init__(url, **kw)
        self.user_env, self.password_env = user_env, password_env
        self._token: tuple[float, str] | None = None
        self._lock = threading.Lock()

    @property
    def has_credentials(self) -> bool:
        return bool(env_secret(self.user_env) and env_secret(self.password_env))

    def _bearer(self) -> dict[str, str]:
        with self._lock:
            if self._token and time.monotonic() - self._token[0] < self.TOKEN_TTL:
                return {"Authorization": f"Bearer {self._token[1]}"}
        if not self.has_credentials:
            raise LabAPIError(f"wazuh : identifiants absents ({self.user_env}, {self.password_env} dans .env)")
        data = self._request("POST", "/security/user/authenticate",
                             auth=(env_secret(self.user_env), env_secret(self.password_env)))
        token = ((data or {}).get("data") or {}).get("token")
        if not token:
            raise LabAPIError("wazuh : authentification sans jeton")
        with self._lock:
            self._token = (time.monotonic(), token)
        return {"Authorization": f"Bearer {token}"}

    def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        self.check_allowed("GET", path)
        try:
            return self._request("GET", path, params=params, headers=self._bearer())
        except LabAPIError as exc:
            if "(401)" in str(exc):  # jeton expiré : une seule nouvelle tentative
                with self._lock:
                    self._token = None
                return self._request("GET", path, params=params, headers=self._bearer())
            raise

    @staticmethod
    def items(data: Any) -> list[dict[str, Any]]:
        return list((((data or {}).get("data") or {}).get("affected_items")) or [])

    def snapshot(self, max_agents: int = 20, max_logs: int = 8, sca_agents: int = 3) -> dict[str, Any]:
        out: dict[str, Any] = {"source": "wazuh", "url": self.url, "observed_at": _now(), "sections": {},
                               "errors": []}

        def section(key: str, fn) -> None:
            try:
                out["sections"][key] = fn()
            except (LabAPIError, ReadOnlyViolation) as exc:
                out["errors"].append(f"{key} : {exc}")
            except Exception as exc:  # noqa: BLE001 - format inattendu : déclaré, jamais deviné
                out["errors"].append(f"{key} : format de réponse inattendu ({type(exc).__name__})")

        def info() -> dict[str, Any]:
            i = (self.items(self.get("/manager/info")) or [{}])[0]
            return {"version": clean(i.get("version"), 20), "type": clean(i.get("type"), 20)}

        def daemons() -> dict[str, Any]:
            st = (self.items(self.get("/manager/status")) or [{}])[0]
            return {"running": sorted(k for k, v in st.items() if v == "running"),
                    "not_running": sorted(f"{k}={clean(v, 12)}" for k, v in st.items() if v != "running")}

        def agents() -> dict[str, Any]:
            data = self.get("/agents", {"select": "id,name,ip,status,os.name,os.version,version,lastKeepAlive",
                                        "limit": max_agents, "sort": "+id"})
            rows = []
            for a in self.items(data):
                os_ = a.get("os") or {}
                rows.append({"id": clean(a.get("id"), 6), "name": clean(a.get("name"), 40),
                             "ip": clean(a.get("ip"), 40), "status": clean(a.get("status"), 20),
                             "os": clean(f"{os_.get('name', '')} {os_.get('version', '')}".strip(), 50),
                             "version": clean(a.get("version"), 24),
                             "last_keepalive": clean(a.get("lastKeepAlive"), 30)})
            total = ((data or {}).get("data") or {}).get("total_affected_items", len(rows))
            return {"total": total, "listed": rows, "by_status": dict(Counter(r["status"] for r in rows))}

        def logs() -> list[dict[str, str]]:
            out_l = []
            for level in ("error", "warning"):
                for e in self.items(self.get("/manager/logs", {"limit": max_logs, "level": level,
                                                               "sort": "-timestamp"})):
                    out_l.append({"ts": clean(e.get("timestamp"), 30), "level": level,
                                  "tag": clean(e.get("tag"), 30), "text": clean(e.get("description"), 160)})
            return sorted(out_l, key=lambda e: e["ts"], reverse=True)[:max_logs]

        section("manager", info)
        section("daemons", daemons)
        section("agents", agents)
        section("logs", logs)
        # SCA (conformité) : agents actifs uniquement, nombre borné
        active = [a["id"] for a in (out["sections"].get("agents") or {}).get("listed", [])
                  if a["status"] == "active"][:sca_agents]
        sca: dict[str, Any] = {}
        for aid in active:
            try:
                sca[aid] = [{"policy": clean(p.get("policy_id") or p.get("name"), 50),
                             "score": p.get("score"), "pass": p.get("pass"), "fail": p.get("fail"),
                             "end_scan": clean(p.get("end_scan"), 30)}
                            for p in self.items(self.get(f"/sca/{aid}"))][:5]
            except (LabAPIError, ReadOnlyViolation) as exc:
                out["errors"].append(f"sca {aid} : {exc}")
        if sca:
            out["sections"]["sca"] = sca
        out["sections"]["alerts"] = ("non disponibles : les alertes Wazuh 4.x sont dans l'indexeur "
                                     "(non configuré) ; seule l'API du serveur est interrogée")
        return out


# ---------------------------------------------------------------------------------------------
# OPNsense (API REST, clé + secret en authentification HTTP Basic)
# ---------------------------------------------------------------------------------------------
class OPNsenseClient(ReadOnlyClient):
    name = "opnsense"
    ALLOWED = (
        ("GET", r"/api/core/system/status"),
        ("GET", r"/api/interfaces/overview/interfacesInfo"),
        ("GET", r"/api/diagnostics/firewall/log"),
    )

    def __init__(self, url: str, key_env: str = "OPNSENSE_API_KEY",
                 secret_env: str = "OPNSENSE_API_SECRET", **kw: Any):
        super().__init__(url, **kw)
        self.key_env, self.secret_env = key_env, secret_env

    @property
    def has_credentials(self) -> bool:
        return bool(env_secret(self.key_env) and env_secret(self.secret_env))

    def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        self.check_allowed("GET", path)
        if not self.has_credentials:
            raise LabAPIError(f"opnsense : identifiants absents ({self.key_env}, {self.secret_env} dans .env)")
        return self._request("GET", path, params=params,
                             auth=(env_secret(self.key_env), env_secret(self.secret_env)))

    def snapshot(self, max_log: int = 200, top: int = 5) -> dict[str, Any]:
        out: dict[str, Any] = {"source": "opnsense", "url": self.url, "observed_at": _now(), "sections": {},
                               "errors": []}

        def section(key: str, fn) -> None:
            try:
                out["sections"][key] = fn()
            except (LabAPIError, ReadOnlyViolation) as exc:
                out["errors"].append(f"{key} : {exc}")
            except Exception as exc:  # noqa: BLE001
                out["errors"].append(f"{key} : format de réponse inattendu ({type(exc).__name__})")

        def system() -> dict[str, Any]:
            d = self.get("/api/core/system/status") or {}
            meta = d.get("metadata") or {}
            sysm = meta.get("system") or {}
            subs = meta.get("subsystems") or []
            return {"message": clean(sysm.get("message"), 120),
                    "subsystems": [clean(s.get("title") or s.get("message") or s, 60)
                                   for s in (subs.values() if isinstance(subs, dict) else subs)][:10]}

        def interfaces() -> list[dict[str, Any]]:
            rows = (self.get("/api/interfaces/overview/interfacesInfo") or {}).get("rows") or []
            return [{"name": clean(r.get("description") or r.get("identifier"), 30),
                     "device": clean(r.get("device"), 16), "status": clean(r.get("status"), 12),
                     "ipv4": clean(r.get("addr4"), 40), "enabled": clean(r.get("enabled"), 6),
                     "link": clean(r.get("link_type"), 12)}
                    for r in rows][:12]

        def firewall() -> dict[str, Any]:
            entries = self.get("/api/diagnostics/firewall/log", {"limit": max_log}) or []
            if isinstance(entries, dict):
                entries = entries.get("rows") or []
            act = Counter(clean(e.get("action"), 10) for e in entries)
            blocked = [e for e in entries if e.get("action") == "block"]
            pair = lambda e: f"{clean(e.get('protoname'), 6)}/{clean(e.get('dstport'), 6) or '-'}"  # noqa: E731
            return {"entries": len(entries), "by_action": dict(act),
                    "by_interface": dict(Counter(clean(e.get("interface"), 10) for e in entries)),
                    "blocked_top_sources": Counter(clean(e.get("src"), 40) for e in blocked).most_common(top),
                    "blocked_top_ports": Counter(pair(e) for e in blocked).most_common(top),
                    "passed_top_ports": Counter(pair(e) for e in entries
                                                if e.get("action") == "pass").most_common(top)}

        section("system", system)
        section("interfaces", interfaces)
        section("firewall_log", firewall)
        return out


# ---------------------------------------------------------------------------------------------
# Rendu et orchestration
# ---------------------------------------------------------------------------------------------
def render(obs: dict[str, Any]) -> str:
    """Texte compact destiné aux modèles : faits datés et sourcés, à traiter comme données."""
    src, s = obs.get("source", "?"), obs.get("sections") or {}
    lines = [f"[{src}] relevé {obs.get('observed_at', '?')} (API en lecture seule)"]
    if src == "wazuh":
        if m := s.get("manager"):
            lines.append(f"- version du serveur Wazuh : {m.get('version')} ({m.get('type')})")
        if d := s.get("daemons"):
            lines.append(f"- démons arrêtés : {', '.join(d['not_running']) or 'aucun'} ; "
                         f"en marche : {len(d['running'])}")
        if a := s.get("agents"):
            lines.append(f"- agents : {a['total']} ({', '.join(f'{k}={v}' for k, v in a['by_status'].items())})")
            for r in a["listed"][:10]:
                lines.append(f"  - {r['id']} {r['name']} · {r['status']} · {r['ip']} · {r['os']} · {r['version']}"
                             f" · dernier contact {r['last_keepalive'] or '?'}")
        if lg := s.get("logs"):
            lines.append("- journaux récents du serveur (erreurs/avertissements) :")
            lines += [f"  - {e['ts']} {e['level']} {e['tag']} : {e['text']}" for e in lg[:6]]
        if sca := s.get("sca"):
            for aid, pols in sca.items():
                lines.append(f"- conformité SCA agent {aid} : " + "; ".join(
                    f"{p['policy']} score {p['score']} % (ok {p['pass']}, échec {p['fail']})" for p in pols))
        if al := s.get("alerts"):
            lines.append(f"- alertes : {al}")
    elif src == "opnsense":
        if sy := s.get("system"):
            lines.append(f"- état système : {sy['message']}"
                         + (f" ; sous-systèmes : {', '.join(sy['subsystems'])}" if sy["subsystems"] else ""))
        if ifs := s.get("interfaces"):
            lines.append("- interfaces : " + "; ".join(
                f"{i['name']} ({i['device']}) {i['status']} {i['ipv4'] or 'sans IPv4'}" for i in ifs))
        if fw := s.get("firewall_log"):
            lines.append(f"- journal du pare-feu (dernières {fw['entries']} entrées) : "
                         f"{', '.join(f'{k}={v}' for k, v in fw['by_action'].items()) or 'vide'}")
            if fw["blocked_top_sources"]:
                lines.append("  - sources les plus bloquées : " + ", ".join(f"{k} ({v})" for k, v in fw["blocked_top_sources"]))
            if fw["blocked_top_ports"]:
                lines.append("  - ports bloqués : " + ", ".join(f"{k} ({v})" for k, v in fw["blocked_top_ports"]))
            if fw["passed_top_ports"]:
                lines.append("  - ports autorisés : " + ", ".join(f"{k} ({v})" for k, v in fw["passed_top_ports"]))
    for e in obs.get("errors") or []:
        lines.append(f"- NON OBSERVÉ : {e}")
    return "\n".join(lines)


class LabObserver:
    """Relevés en lecture seule des VM dotées d'une API (config/lab.yaml → machines.<id>.api)."""

    def __init__(self, cfg: dict[str, Any] | None = None, clients: dict[str, Any] | None = None):
        cfg = cfg or {}
        ocfg = cfg.get("observations") or {}
        self.enabled = bool(ocfg.get("enabled", True))
        self.max_chars = int(ocfg.get("max_chars", 3000))
        self.cache_ttl = float(ocfg.get("cache_ttl_s", 60))
        self.clients: dict[str, Any] = dict(clients or {})
        if clients is None:
            timeout = float(ocfg.get("timeout_s", 8))
            for mid, m in (cfg.get("machines") or {}).items():
                api = (m or {}).get("api") or {}
                kind = str(api.get("type") or mid).lower()
                url = str(api.get("url") or "").strip()
                if not url:
                    continue
                verify = api.get("ca_file") or bool(api.get("verify_tls", True))
                if kind == "wazuh":
                    self.clients[mid] = WazuhClient(url, api.get("user_env", "WAZUH_API_USER"),
                                                    api.get("password_env", "WAZUH_API_PASSWORD"),
                                                    verify_tls=verify, timeout=timeout)
                elif kind == "opnsense":
                    self.clients[mid] = OPNsenseClient(url, api.get("key_env", "OPNSENSE_API_KEY"),
                                                       api.get("secret_env", "OPNSENSE_API_SECRET"),
                                                       verify_tls=verify, timeout=timeout)
        self._cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self._lock = threading.Lock()

    def supported(self, mid: str) -> bool:
        return mid in self.clients

    def observe_one(self, mid: str, fresh: bool = False) -> dict[str, Any]:
        client = self.clients.get(mid)
        if client is None:
            return {"source": mid, "observed_at": _now(), "sections": {},
                    "errors": ["aucune API configurée pour cette machine (config/local/lab.yaml)"]}
        now = time.monotonic()
        with self._lock:
            hit = self._cache.get(mid)
            if hit and not fresh and now - hit[0] < self.cache_ttl:
                return hit[1]
        try:
            obs = client.snapshot()
        except Exception as exc:  # noqa: BLE001 - jamais d'observation inventée
            log.warning("observation %s impossible : %s", mid, type(exc).__name__)
            obs = {"source": mid, "observed_at": _now(), "sections": {}, "errors": [f"relevé impossible : {exc}"]}
        obs["machine"] = mid
        with self._lock:
            self._cache[mid] = (now, obs)
        return obs

    def observe(self, environment: dict[str, Any] | None, fresh: bool = False) -> dict[str, Any]:
        """Relevés des dépendances d'une mission. Seules les VM sondées « up » sont interrogées."""
        result: dict[str, Any] = {"observed": {}, "skipped": {}, "text": ""}
        if not self.enabled or not environment:
            return result
        for mid in environment.get("dependencies") or []:
            state = ((environment.get("states") or {}).get(mid) or {}).get("state")
            if not self.supported(mid):
                continue
            if state != "up":
                result["skipped"][mid] = f"non interrogée : VM {state or 'inconnue'}"
                continue
            result["observed"][mid] = self.observe_one(mid, fresh)
        if result["observed"]:
            body = "\n".join(render(o) for o in result["observed"].values())
            if len(body) > self.max_chars:
                body = body[: self.max_chars - 20] + "\n… (tronqué)"
            result["text"] = body
        return result

    @staticmethod
    def summary(result: dict[str, Any]) -> str:
        parts = []
        for mid, o in (result.get("observed") or {}).items():
            n_ok, n_err = len(o.get("sections") or {}), len(o.get("errors") or [])
            parts.append(f"{mid} : {n_ok} rubrique(s) relevée(s)" + (f", {n_err} non observée(s)" if n_err else ""))
        parts += [f"{mid} : {why}" for mid, why in (result.get("skipped") or {}).items()]
        return " ; ".join(parts) or "aucune observation"
