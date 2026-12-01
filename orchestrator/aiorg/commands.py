"""Couche de commandes commune (Telegram, API /command, CLI).

Comprend les commandes slash et des formulations naturelles en français :
  « Lance une analyse de sécurité du serveur web »   -> mission
  « Consulte l'expert réseau : … »                  -> consultation ciblée
  « Fais débattre trois spécialistes sur … »         -> débat
  « Crée un nouvel expert Python »                   -> création d'agent
  « Montre-moi les agents disponibles »              -> liste
  « Quel est l'état des projets ? »                  -> statut
  « Arrête la mission »                              -> arrêt
  « Approuve cette action »                          -> approbation
Tout le reste est traité comme une nouvelle mission.
"""
from __future__ import annotations

import logging
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Callable

from .approval.permissions import ALL_PERMISSIONS, ELEVATED, PermissionDenied
from .approval.service import DECISION_FR, EXEC_FR, ApprovalError
from .budget import MissionStopped
from .models import Actor
from .registry.registry import EDITABLE_FIELDS, SYSTEM_AGENTS, RegistryError
from .utils.text import truncate

log = logging.getLogger("aiorg.commands")

NUMBERS = {"un": 1, "une": 1, "deux": 2, "trois": 3, "quatre": 4, "cinq": 5}
HELP = """Commandes disponibles
• Texte libre ou /mission <demande> [--local] — lancer une mission
• /consult <agent> <question> — consulter un spécialiste (ex. /consult réseau …)
• /debate <n|id1,id2> <sujet> — faire débattre des spécialistes
• /agents — agents actifs · /agent <id> — fiche · /catalog — spécialistes activables
• /create <description> — créer un spécialiste · /activate <id> — activer depuis le catalogue
• /edit <id> <champ> <valeur> — modifier (name, role, model_profile, system_prompt, aliases, skills)
• /enable <id> · /disable <id> · /delete <id> confirmer
• /grant <id> <permission> confirmer · /revoke <id> <permission>
• /status — missions · /show <id> — détail · /report <id> — rapport complet
• /stop [id] — arrêter une mission · /pending — approbations en attente
• /approve [id] [code] · /reject [id] · /retry <id> — reprendre une exécution bloquée
• /lab — état des VM du laboratoire · /rerun <mission> — relancer quand l'environnement est disponible
• /observe <wazuh|opnsense> — relevé réel en lecture seule (version, agents, interfaces, journal du pare-feu)
• /testapproval — test contrôlé du cycle d'approbation (action sans effet)
• /killswitch — ARRÊT D'URGENCE · /resume — reprise
• /budget — coûts · /memory <requête> — rechercher · /validate <mission> — valider un rapport
• /reference <fait> — ajouter un fait établi au référentiel du vérificateur · /reference — liste
• /health — état des services"""


@dataclass
class Reply:
    text: str
    buttons: list[list[dict[str, str]]] = field(default_factory=list)
    document: tuple[str, str] | None = None  # (nom de fichier, contenu)
    mission_id: str | None = None


def _fold(s: str) -> str:
    return unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower().strip()


HASH_PREFIX = 12  # caractères de l'empreinte d'action portés par les boutons (callback_data <= 64 octets)


def approval_buttons(item: dict[str, Any]) -> list[list[dict[str, str]]]:
    """Boutons liés à l'action EXACTE présentée : l'empreinte voyage avec la décision."""
    h = (item.get("action_hash") or "")[:HASH_PREFIX]
    return [[{"text": f"✅ Approuver #{item['id']}", "data": f"apr:{item['id']}:{item['code']}:{h}"},
             {"text": "❌ Rejeter", "data": f"rej:{item['id']}:{h}"}]]


def format_approval(item: dict[str, Any]) -> str:
    a = item["action"]
    lines = [f"🔐 Approbation requise #{item['id']} — risque {item['risk'].upper()}",
             f"Agent : {item['agent_id']} · mission : {item.get('mission_id') or '—'}",
             f"Type : {item['action_type']}", f"Description : {a.get('description', '')}"]
    if a.get("command"):
        lines.append(f"Commande : {a['command']}")
    if a.get("target"):
        lines.append(f"Cible : {a['target']}")
    if a.get("justification"):
        lines.append(f"Justification : {truncate(a['justification'], 300)}")
    lines.append(f"Motifs : {'; '.join(item.get('reasons') or [])}")
    if item["risk"] in ("high", "critical"):
        lines.append(f"Confirmation texte : /approve {item['id']} {item['code']}")
    lines.append(f"Expire : {item['expires_at']:%Y-%m-%d %H:%M} UTC")
    if item.get("action_hash"):
        lines.append(f"Empreinte de l'action : {item['action_hash'][:HASH_PREFIX]}")
    return "\n".join(lines)


class CommandService:
    def __init__(self, manager, registry, factory, approvals, memory, db, audit, spend_guard, router):
        self.manager = manager
        self.registry = registry
        self.factory = factory
        self.approvals = approvals
        self.memory = memory
        self.db = db
        self.audit = audit
        self.spend_guard = spend_guard
        self.router = router
        self.background = True
        self.health: Callable[[], dict[str, Any]] | None = None

    # -- analyse d'intention ---------------------------------------------------------
    def parse(self, text: str) -> tuple[str, str]:
        raw = (text or "").strip()
        if raw.startswith("/"):
            head, _, rest = raw[1:].partition(" ")
            return head.split("@")[0].lower(), rest.strip()
        f = _fold(raw)
        rules: list[tuple[str, str]] = [
            (r"^(arret d'urgence|kill ?switch|urgence stop)", "killswitch"),
            (r"^(reprends|reprise|desactive l'arret)", "resume"),
            (r"^(montre|liste|affiche|quels sont)(-moi)?\b.*\b(agents|specialistes|experts)\b", "agents"),
            (r"^(cree|creer|creation)(-moi| moi)?\b", "create"),
            (r"^consulte\b", "consult"),
            (r"^fais debattre\b|^organise un debat\b", "debate"),
            (r"^(quel|quels|quelle)\b.*\b(etat|statut)\b|^(etat|statut) des (projets|missions)", "status"),
            (r"^(arrete|stoppe|annule)\b.*\bmission", "stop"),
            (r"^(approuve|j'approuve|valide l'action)\b", "approve"),
            (r"^(rejette|refuse)\b", "reject"),
            (r"^(budget|combien.*(coute|depense))", "budget"),
            (r"^(aide|help)\b", "help"),
        ]
        for pat, cmd in rules:
            if re.search(pat, f):
                return cmd, raw
        return "mission", raw

    def handle(self, text: str, actor: Actor) -> Reply:
        cmd, arg = self.parse(text)
        handler = getattr(self, f"cmd_{cmd}", None)
        if handler is None:
            return Reply(f"Commande inconnue : /{cmd}\n\n{HELP}")
        try:
            return handler(arg, actor)
        except (PermissionDenied, PermissionError) as exc:
            return Reply(f"⛔ Refusé : {exc}")
        except (RegistryError, ApprovalError, MissionStopped, ValueError) as exc:
            return Reply(f"⚠ {exc}")
        except Exception as exc:  # noqa: BLE001
            log.exception("commande en échec")
            return Reply(f"❌ Erreur interne : {type(exc).__name__}")

    # -- aide / état ---------------------------------------------------------------------
    def cmd_help(self, arg: str, actor: Actor) -> Reply:
        return Reply(HELP)

    cmd_start = cmd_help

    def cmd_health(self, arg: str, actor: Actor) -> Reply:
        h = self.health() if self.health else {}
        prov = ", ".join(f"{k}={'OK' if v['available'] else 'KO'}" for k, v in h.get("providers", {}).items())
        return Reply(f"État : {h.get('status')} · base : {h.get('database')} · mode IA : {h.get('llm_mode')}\n"
                     f"Fournisseurs : {prov or '—'}\nExécuteur : {h.get('executor')} · "
                     f"arrêt d'urgence : {'ACTIF' if h.get('killswitch') else 'inactif'}\n"
                     f"Agents actifs : {h.get('agents_enabled')} · dépensé aujourd'hui : "
                     f"{h.get('spent_today_usd')} / {h.get('daily_budget_usd')} USD")

    def cmd_budget(self, arg: str, actor: Actor) -> Reply:
        return Reply(f"Dépenses cloud : aujourd'hui {self.spend_guard.spent_today():.4f} USD "
                     f"(plafond {self.spend_guard.daily_budget_usd:.2f}) · 7 jours "
                     f"{self.spend_guard.spent_since(7):.4f} USD · 30 jours {self.spend_guard.spent_since(30):.4f} USD")

    # -- agents --------------------------------------------------------------------------
    def cmd_agents(self, arg: str, actor: Actor) -> Reply:
        lines = ["Agents actifs :"]
        for s in self.registry.list(enabled_only=True):
            lines.append(f"• {s.id} — {s.name} [{s.department}, profil {s.model_profile}]")
        disabled = [s.id for s in self.registry.list() if not s.enabled]
        if disabled:
            lines.append(f"Désactivés : {', '.join(disabled)}")
        lines.append("Catalogue : /catalog")
        return Reply("\n".join(lines))

    def _ids_usage(self, command: str, enabled: bool | None) -> Reply:
        """Réponse à une commande d'agent sans identifiant : usage + identifiants pertinents."""
        specs = [s for s in self.registry.list() if enabled is None or s.enabled == enabled]
        label = {True: "actifs", False: "désactivés", None: "existants"}[enabled]
        ids = ", ".join(s.id for s in specs) or "aucun"
        return Reply(f"Usage : {command} <id>\nAgents {label} : {ids}")

    def cmd_agent(self, arg: str, actor: Actor) -> Reply:
        if not arg.strip():
            return self._ids_usage("/agent", None)
        spec = self.registry.get(arg.strip()) or self.registry.resolve(arg)
        if not spec:
            return Reply(f"Agent introuvable : {arg}")
        return Reply(f"{spec.name} ({spec.id}) — {'actif' if spec.enabled else 'désactivé'}\n"
                     f"Département : {spec.department} · profil modèle : {spec.model_profile} · "
                     f"escalade : {spec.allow_escalation} · v{spec.version}\n"
                     f"Rôle : {spec.role}\nCompétences : {', '.join(spec.skills)}\n"
                     f"Alias : {', '.join(spec.aliases)}\nPermissions : {', '.join(spec.permissions)}\n"
                     f"Créé par : {spec.created_by}")

    def cmd_catalog(self, arg: str, actor: Actor) -> Reply:
        lines = ["Catalogue (/activate <id>) :"]
        for dept, items in self.factory.catalog().items():
            ids = [f"{it['id']}{' ✓' if self.registry.get(it['id']) else ''}" for it in items or []]
            lines.append(f"[{dept}] " + ", ".join(ids))
        return Reply("\n".join(lines))

    def cmd_activate(self, arg: str, actor: Actor) -> Reply:
        agent_id = arg.strip()
        if not agent_id:
            return Reply("Usage : /activate <id> — catalogue : /catalog · agent désactivé : /enable <id>")
        # Agent déjà enregistré (créé dynamiquement ou activé auparavant) : simple réactivation,
        # permissions inchangées — au lieu de « absent du catalogue » (constaté sur le HP).
        existing = self.registry.get(agent_id)
        if existing:
            if existing.enabled:
                return Reply(f"{existing.id} est déjà actif.")
            spec = self.registry.set_enabled(agent_id, True, actor)
            return Reply(f"✅ {spec.id} réactivé — permissions inchangées : {', '.join(spec.permissions)}")
        spec = self.factory.activate_from_catalog(agent_id, actor)
        return Reply(f"✅ {spec.name} ({spec.id}) activé — permissions par défaut : {', '.join(spec.permissions)}")

    def cmd_create(self, arg: str, actor: Actor) -> Reply:
        desc = re.sub(r"^(?i:cr[ée]er?|cr[ée]ation)(-moi| moi)?\s*", "", arg).strip()
        desc = re.sub(r"^(un|une)\s+(nouvel(le)?\s+)?(expert|specialiste|spécialiste|agent)\s+(en\s+|de\s+|du\s+)?",
                      "", desc, flags=re.I).strip(" .:")
        if len(desc) < 3:
            return Reply("Précisez le domaine : /create <description>")
        spec = self.factory.create_from_request(desc, actor)
        return Reply(f"✅ Spécialiste créé : {spec.name} ({spec.id})\nDépartement : {spec.department} · "
                     f"profil : {spec.model_profile}\nCompétences : {', '.join(spec.skills[:8])}\n"
                     f"Permissions (sûres, par défaut) : {', '.join(spec.permissions)}\n"
                     f"Modifier : /edit {spec.id} <champ> <valeur> · désactiver : /disable {spec.id}")

    def cmd_edit(self, arg: str, actor: Actor) -> Reply:
        parts = arg.split(maxsplit=2)
        if len(parts) < 3:
            return Reply(f"Usage : /edit <id> <champ> <valeur> — champs : {', '.join(sorted(EDITABLE_FIELDS))}")
        agent_id, fld, value = parts
        fld = {"profile": "model_profile", "prompt": "system_prompt"}.get(fld, fld)
        val: Any = value
        if fld in ("aliases", "skills"):
            val = [v.strip() for v in value.split(",") if v.strip()]
        elif fld == "allow_escalation":
            val = value.lower() in ("1", "true", "oui", "yes")
        spec = self.registry.update(agent_id, {fld: val}, actor)
        return Reply(f"✅ {spec.id} mis à jour ({fld}) — version {spec.version}")

    def cmd_enable(self, arg: str, actor: Actor) -> Reply:
        if not arg.strip():
            return self._ids_usage("/enable", False)
        spec = self.registry.set_enabled(arg.strip(), True, actor)
        return Reply(f"✅ {spec.id} activé")

    def cmd_disable(self, arg: str, actor: Actor) -> Reply:
        if not arg.strip():
            return self._ids_usage("/disable", True)
        spec = self.registry.set_enabled(arg.strip(), False, actor)
        return Reply(f"⏸ {spec.id} désactivé")

    def cmd_delete(self, arg: str, actor: Actor) -> Reply:
        parts = arg.split()
        if not parts:
            return Reply(f"Usage : /delete <id> confirmer\n"
                         f"Agents existants : {', '.join(s.id for s in self.registry.list()) or 'aucun'}")
        if len(parts) < 2 or _fold(parts[1]) not in ("confirmer", "confirm"):
            return Reply(f"Suppression définitive de {parts[0]} : confirmez avec /delete {parts[0]} confirmer "
                         f"(alternative réversible : /disable {parts[0]})")
        self.registry.delete(parts[0], actor)
        return Reply(f"🗑 {parts[0]} supprimé")

    def cmd_grant(self, arg: str, actor: Actor) -> Reply:
        parts = arg.split()
        if len(parts) < 2:
            return Reply(f"Usage : /grant <id> <permission> confirmer — permissions : {', '.join(sorted(ALL_PERMISSIONS))}")
        agent_id, perm = parts[0], parts[1]
        if perm in ELEVATED and (len(parts) < 3 or _fold(parts[2]) not in ("confirmer", "confirm")):
            return Reply(f"⚠ '{perm}' est une permission ÉLEVÉE. Les actions resteront soumises à approbation.\n"
                         f"Confirmez : /grant {agent_id} {perm} confirmer")
        spec = self.registry.get(agent_id)
        if not spec:
            return Reply(f"Agent introuvable : {agent_id}")
        spec = self.registry.set_permissions(agent_id, sorted(set(spec.permissions) | {perm}), actor)
        return Reply(f"🔑 {agent_id} : permissions = {', '.join(spec.permissions)}")

    def cmd_revoke(self, arg: str, actor: Actor) -> Reply:
        parts = arg.split()
        if len(parts) < 2:
            return Reply("Usage : /revoke <id> <permission>")
        spec = self.registry.get(parts[0])
        if not spec:
            return Reply(f"Agent introuvable : {parts[0]}")
        spec = self.registry.set_permissions(parts[0], [p for p in spec.permissions if p != parts[1]], actor)
        return Reply(f"🔒 {parts[0]} : permissions = {', '.join(spec.permissions)}")

    # -- missions ---------------------------------------------------------------------------
    def _launch(self, request: str, actor: Actor, mode: str | None = None,
                agent_ids: list[str] | None = None) -> Reply:
        local = bool(re.search(r"(--local|#local)\b", request))
        request = re.sub(r"\s*(--local|#local)\b", "", request).strip()
        if len(request) < 3:
            return Reply("Demande trop courte.")
        if self.background:
            mid = self.manager.start_mission(request, actor, mode=mode, agent_ids=agent_ids, local_only=local)
        else:
            mid = self.manager.create_mission(request, actor, mode=mode, agent_ids=agent_ids, local_only=local)
            self.manager.run_mission(mid)
        who = f" · spécialistes : {', '.join(agent_ids)}" if agent_ids else ""
        return Reply(f"🚀 Mission {mid} lancée (mode {mode or 'auto'}{who}"
                     f"{' · LOCAL UNIQUEMENT' if local else ''}).\nSuivi : /show {mid} · arrêt : /stop {mid}",
                     mission_id=mid)

    def cmd_mission(self, arg: str, actor: Actor) -> Reply:
        text = re.sub(r"^(?i:lance[rz]?)\s+(une?\s+)?", "", arg).strip() or arg
        return self._launch(text, actor)

    def cmd_consult(self, arg: str, actor: Actor) -> Reply:
        txt = re.sub(r"^(?i:consulte[rz]?)\s+", "", arg).strip()
        m = re.match(r"^(?:l['’]\s*|le |la )?(?:expert|specialiste|spécialiste|agent)?\s*([\w\-éèêàç]+)\s*[:,\-–]?\s*(.*)$",
                     txt, re.I | re.S)
        if not m:
            return Reply("Usage : /consult <agent> <question>")
        name, question = m.group(1), m.group(2).strip()
        spec = self.registry.get(name) or self.registry.resolve(name)
        if not spec or spec.id in SYSTEM_AGENTS:
            return Reply(f"Spécialiste introuvable : {name} (voir /agents)")
        if not question:
            question = f"Donne ton analyse d'expert ({spec.name}) sur l'état actuel des sujets en cours."
        return self._launch(question, actor, mode="single", agent_ids=[spec.id])

    def cmd_debate(self, arg: str, actor: Actor) -> Reply:
        txt = re.sub(r"^(?i:fais d[ée]battre|organise un d[ée]bat)\s*", "", arg).strip()
        count, ids = 3, []
        m = re.match(r"^(\d+|un|une|deux|trois|quatre|cinq)\s+(?:sp[ée]cialistes|experts|agents)\s*(.*)$", txt, re.I | re.S)
        if m:
            count = int(m.group(1)) if m.group(1).isdigit() else NUMBERS[_fold(m.group(1))]
            txt = m.group(2)
        else:
            m2 = re.match(r"^([\w\-]+(?:\s*,\s*[\w\-]+)+)\s+(.*)$", txt, re.S)
            if m2:
                ids = [x.strip() for x in m2.group(1).split(",")]
                txt = m2.group(2)
        topic = re.sub(r"^(?i:sur|à propos de|concernant)\s+", "", txt).strip(" :")
        if len(topic) < 3:
            return Reply("Précisez le sujet : /debate 3 <sujet> ou /debate id1,id2 <sujet>")
        if ids:
            resolved = [(self.registry.get(i) or self.registry.resolve(i)) for i in ids]
            agent_ids = [s.id for s in resolved if s and s.id not in SYSTEM_AGENTS]
        else:
            count = max(2, min(count, self.manager.limits.max_specialists))
            agent_ids = [s.id for s in self.registry.find_by_text(topic, limit=count)]
            for s in self.registry.specialists():
                if len(agent_ids) >= count:
                    break
                if s.id not in agent_ids:
                    agent_ids.append(s.id)
        if len(agent_ids) < 2:
            return Reply("Un débat exige au moins deux spécialistes actifs.")
        return self._launch(topic, actor, mode="debate", agent_ids=agent_ids)

    def cmd_status(self, arg: str, actor: Actor) -> Reply:
        rows = self.manager.list_missions(10)
        if not rows:
            return Reply("Aucune mission.")
        icons = {"running": "⏳", "pending": "🕓", "completed": "✅", "awaiting_approval": "🔐",
                 "partial": "⚠", "stopped": "⏹", "failed": "❌"}
        lines = ["Missions récentes :"]
        for r in rows:
            u = r.get("usage") or {}
            lines.append(f"{icons.get(r['status'], '•')} {r['id']} [{r['status']}] {truncate(r['title'], 60)}"
                         f" · {u.get('llm_calls', 0)} appels · {u.get('cost_usd', 0):.3f} USD")
        pend = self.approvals.list("pending")
        if pend:
            lines.append(f"🔐 {len(pend)} approbation(s) en attente : /pending")
        return Reply("\n".join(lines))

    def _mission_or_latest(self, arg: str) -> dict[str, Any] | None:
        """Mission désignée, ou la plus récente si aucun identifiant n'est donné (/show, /report seuls)."""
        mid = arg.strip()
        if mid:
            return self.manager.get_mission(mid)
        rows = self.manager.list_missions(1)
        return self.manager.get_mission(rows[0]["id"]) if rows else None

    def cmd_show(self, arg: str, actor: Actor) -> Reply:
        m = self._mission_or_latest(arg)
        if not m:
            return Reply("Mission introuvable." if arg.strip() else "Aucune mission.")
        plan = m.get("plan") or {}
        agents = [s.get("agent_id") for s in plan.get("subtasks", [])] if plan else []
        summary = ((m.get("result") or {}).get("synthesis") or {}).get("summary", "")
        return Reply(f"Mission {m['id']} — {m['status']}\nDemande : {truncate(m['request'], 300)}\n"
                     f"Mode : {m['mode']} · spécialistes : {', '.join(a for a in agents if a) or '—'}\n"
                     f"Synthèse : {truncate(summary, 1200) or '(en cours)'}\n"
                     f"{'Erreur : ' + m['error'] if m.get('error') else ''}"
                     f"Rapport complet : /report {m['id']}")

    def cmd_report(self, arg: str, actor: Actor) -> Reply:
        m = self._mission_or_latest(arg)
        if not m or not m.get("report"):
            return Reply("Rapport indisponible (mission inconnue ou en cours).")
        return Reply(truncate(m["report"], 3500), document=(f"rapport-{m['id']}.md", m["report"]))

    def cmd_stop(self, arg: str, actor: Actor) -> Reply:
        mid = arg.strip()
        mid = mid if re.fullmatch(r"M[0-9a-f]{12}", mid or "") else ""
        targets = [mid] if mid else [r["id"] for r in self.manager.running()]
        if not targets:
            return Reply("Aucune mission en cours.")
        stopped = [t for t in targets if self.manager.stop_mission(t, actor)]
        return Reply(f"⏹ Mission(s) arrêtée(s) : {', '.join(stopped) or 'aucune'}")

    # -- approbations ------------------------------------------------------------------------
    def cmd_pending(self, arg: str, actor: Actor) -> Reply:
        items = self.approvals.list("pending")
        if not items:
            return Reply("Aucune approbation en attente.")
        if len(items) == 1:
            return Reply(format_approval(items[0]), buttons=approval_buttons(items[0]))
        lines = ["Approbations en attente :"] + [
            f"#{i['id']} [{i['risk']}] {i['agent_id']} · {i['action_type']} : "
            f"{truncate(i['action'].get('description', ''), 80)}" for i in items]
        lines.append("Détail et boutons : /pending <id> · décision : /approve <id> [code] · /reject <id>")
        if arg.strip().isdigit():
            item = self.approvals.get(int(arg))
            if item:
                return Reply(format_approval(item), buttons=approval_buttons(item))
        return Reply("\n".join(lines))

    @staticmethod
    def _split_hash(arg: str) -> tuple[str, str | None]:
        """Extrait l'empreinte « h=<hex> » transmise par un bouton Telegram."""
        m = re.search(r"(?:^|\s)h=([0-9a-f]{6,64})\b", arg)
        return (arg.replace(m.group(0), " ").strip(), m.group(1)) if m else (arg, None)

    def _mission_state(self, approval_id: int) -> str:
        item = self.approvals.get(approval_id) or {}
        mid = item.get("mission_id")
        if not mid:
            return ""
        m = self.manager.get_mission(mid) or {}
        return f"\nMission {mid} : {m.get('status', 'introuvable')}"

    def _target_approval(self, arg: str) -> tuple[int | None, str | None, str | None]:
        tokens = arg.split()
        code = None
        if tokens and tokens[0].lstrip("#").isdigit():
            if len(tokens) > 1 and re.fullmatch(r"[0-9A-Fa-f]{6}", tokens[1]):
                code = tokens[1]
            return int(tokens[0].lstrip("#")), code, None
        if tokens and re.fullmatch(r"[0-9A-Fa-f]{6}", tokens[0]):
            code = tokens[0]
        pend = self.approvals.list("pending")
        if len(pend) == 1:
            return int(pend[0]["id"]), code, None
        if not pend:
            return None, None, "Aucune approbation en attente."
        return None, None, "Plusieurs demandes en attente : précisez /approve <id>."

    def cmd_approve(self, arg: str, actor: Actor) -> Reply:
        arg = re.sub(r"^(?i:j'?approuve|approuve[rz]?|valide l'action)\s*", "", arg)
        arg = re.sub(r"^(?i:cette action|l'action)\s*", "", arg)
        arg, presented = self._split_hash(arg)
        aid, code, err = self._target_approval(arg)
        if err:
            return Reply(err)
        res = self.approvals.approve(aid, actor, code, presented_hash=presented)
        r = res.get("result") or {}
        state = EXEC_FR.get(res.get("exec_status"), res.get("exec_status") or "non exécutée")
        return Reply(f"✅ Approbation #{aid} accordée.\nExécution : {state} — {r.get('reason', '')}".rstrip(" —")
                     + self._mission_state(aid))

    def cmd_reject(self, arg: str, actor: Actor) -> Reply:
        arg = re.sub(r"^(?i:rejette[rz]?|refuse[rz]?)\s*", "", arg)
        arg, presented = self._split_hash(arg)
        aid, _, err = self._target_approval(arg)
        if err:
            return Reply(err)
        self.approvals.reject(aid, actor, presented_hash=presented)
        return Reply(f"❌ Demande #{aid} rejetée : l'action ne sera pas exécutée." + self._mission_state(aid))

    def cmd_retry(self, arg: str, actor: Actor) -> Reply:
        tok = arg.strip().lstrip("#")
        if not tok.isdigit():
            blocked = [i for i in self.approvals.list("approved", limit=50) if i.get("exec_status") == "blocked"]
            if not blocked:
                return Reply("Aucune exécution bloquée. Usage : /retry <id>")
            return Reply("Exécutions bloquées : " + ", ".join(
                f"#{i['id']} ({truncate((i.get('result') or {}).get('reason', ''), 120)})" for i in blocked)
                + "\nUsage : /retry <id>")
        aid = int(tok)
        r = self.approvals.retry(aid, actor)
        item = self.approvals.get(aid) or {}
        return Reply(f"🔁 Reprise de #{aid} : {EXEC_FR.get(item.get('exec_status'), item.get('exec_status'))}"
                     f" — {r.get('reason', '')}".rstrip(" —") + self._mission_state(aid))

    def cmd_testapproval(self, arg: str, actor: Actor) -> Reply:
        if actor.kind != "owner":
            raise PermissionDenied("propriétaire uniquement")
        mid, aid = self.manager.start_approval_selftest(actor, truncate(arg.strip(), 40, ""))
        return Reply(f"🧪 Test contrôlé : mission {mid}, demande #{aid} (action interne sans effet).\n"
                     "Utilisez les boutons de la notification (approuver ou rejeter), puis /show " + mid,
                     mission_id=mid)

    def cmd_lab(self, arg: str, actor: Actor) -> Reply:
        lab = getattr(self.manager, "lab", None)
        if lab is None or not lab.machines:
            return Reply("Aucune VM déclarée (config/lab.yaml).")
        from .lab import STATE_FR
        icons = {"up": "🟢", "down": "🔴", "unknown": "⚪"}
        states = lab.status_all(fresh=True)
        lines = ["VM du laboratoire (sonde en lecture seule, aucune VM n'est démarrée) :"]
        lines += [f"{icons.get(s['state'], '•')} {s['name']} — {STATE_FR.get(s['state'], s['state'])} · {s['detail']}"
                  for s in states.values()]
        observer = getattr(self.manager, "observer", None)
        if observer is not None and observer.clients:
            lines.append("Relevé en lecture seule : /observe " + " | ".join(sorted(observer.clients)))
        if any(s["state"] != "up" for s in states.values()):
            lines.append("Les missions et actions qui en dépendent ne seront ni exécutées ni validées en réel.")
        return Reply("\n".join(lines))

    def cmd_observe(self, arg: str, actor: Actor) -> Reply:
        """Relevé réel en LECTURE SEULE d'une VM dotée d'une API (aucune modification possible)."""
        observer = getattr(self.manager, "observer", None)
        lab = getattr(self.manager, "lab", None)
        if observer is None or not observer.clients:
            return Reply("Aucune API de laboratoire configurée (config/local/lab.yaml → machines.<id>.api.url).")
        mid = (arg.split() or [""])[0].lower()
        if mid not in observer.clients:
            return Reply("Usage : /observe <" + "|".join(sorted(observer.clients)) + "> — relevé en lecture seule.")
        from .lab import STATE_FR, render
        state = lab.check_one(mid, fresh=True) if lab is not None else {"state": "unknown", "detail": ""}
        if state.get("state") != "up":
            return Reply(f"{mid} : {STATE_FR.get(state.get('state'), state.get('state'))} — {state.get('detail', '')}. "
                         "Aucun relevé (aucune VM n'est démarrée automatiquement).")
        obs = observer.observe_one(mid, fresh=True)
        self.audit.record(actor.label, "lab.observation", {
            "machine": mid, "at": obs.get("observed_at"), "sections": sorted(obs.get("sections") or {}),
            "errors": len(obs.get("errors") or [])})
        text = render(obs)
        return Reply(text if len(text) <= 3800 else text[:3780] + "\n… (tronqué)")

    def cmd_rerun(self, arg: str, actor: Actor) -> Reply:
        if actor.kind != "owner":
            raise PermissionDenied("propriétaire uniquement")
        tokens = arg.split()
        mid = next((t for t in tokens if re.fullmatch(r"M[0-9a-f]{12}", t)), "")
        m = self.manager.get_mission(mid) if mid else None
        if not m:
            return Reply("Usage : /rerun <mission> [analyse] — relance la même demande quand l'environnement est disponible.")
        env = self.manager.assess_environment(m["request"]) or {}
        if env.get("dependencies") and not env.get("available") and "analyse" not in tokens:
            from .lab import LabMonitor
            return Reply(f"⏸ Relance de {mid} différée : {LabMonitor.describe(env)}.\n"
                         "Aucune VM n'est démarrée automatiquement. Démarrez-les puis /lab et /rerun "
                         f"{mid} ; ou /rerun {mid} analyse pour une analyse théorique sans validation réelle.")
        plan = m.get("plan") or {}
        kw = dict(mode=m.get("mode") if m.get("mode") != "auto" else None,
                  agent_ids=plan.get("explicit_agents"), local_only=bool(m["local_only"]))
        if self.background:
            new = self.manager.start_mission(m["request"], actor, **kw)
        else:
            new = self.manager.create_mission(m["request"], actor, **kw)
            self.manager.run_mission(new)
        self.audit.record(actor.label, "mission.rerun", {"from": mid, "mission_id": new,
                                                         "environment": env.get("states")})
        return Reply(f"▶ Mission {new} relancée depuis {mid}.", mission_id=new)

    # -- arrêt d'urgence ------------------------------------------------------------------------
    def cmd_killswitch(self, arg: str, actor: Actor) -> Reply:
        if actor.kind != "owner":
            raise PermissionDenied("propriétaire uniquement")
        self.db.set_state("killswitch", True)
        stopped = [r["id"] for r in self.manager.running() if self.manager.stop_mission(r["id"], actor)]
        self.audit.record(actor.label, "killswitch.on", {"stopped": stopped})
        return Reply(f"🛑 ARRÊT D'URGENCE ACTIVÉ. Missions stoppées : {', '.join(stopped) or 'aucune'}. "
                     "Aucune action ni appel modèle ne sera exécuté. Reprise : /resume")

    def cmd_resume(self, arg: str, actor: Actor) -> Reply:
        if actor.kind != "owner":
            raise PermissionDenied("propriétaire uniquement")
        self.db.set_state("killswitch", False)
        self.audit.record(actor.label, "killswitch.off", {})
        return Reply("▶ Arrêt d'urgence levé. Les missions stoppées ne reprennent pas automatiquement.")

    # -- mémoire --------------------------------------------------------------------------------
    def cmd_memory(self, arg: str, actor: Actor) -> Reply:
        if not arg.strip():
            st = self.memory.stats()
            return Reply(f"Mémoire : {st.get('individual', 0)} souvenirs individuels · "
                         f"{st.get('collective', 0)} collectifs. Recherche : /memory <requête>")
        hits = self.memory.search(arg, k=5)
        if not hits:
            return Reply("Aucun résultat.")
        return Reply("\n".join(f"• [{h['scope']}/{h['kind']}{' ✓' if h['validated'] else ''}] "
                               f"{truncate(h['title'], 60)} ({h['score']:.2f}) — {truncate(h['content'], 160)}"
                               for h in hits))

    def cmd_reference(self, arg: str, actor: Actor) -> Reply:
        """Référentiel validé : faits établis par le propriétaire, fournis au vérificateur indépendant
        comme seule source de vérité (les modèles locaux se trompent sur des faits précis)."""
        if actor.kind != "owner":
            raise PermissionDenied("seul le propriétaire alimente le référentiel validé")
        text = arg.strip()
        if not text:
            rows = [r for r in self.memory.recent(scope="collective", limit=200)
                    if r["validated"] and r["kind"] == "knowledge"][:15]
            lines = ["Référentiel validé (fourni au vérificateur) :"]
            lines += [f"• {r['id']} — {truncate(r['title'], 200)}" for r in rows] or ["(vide)"]
            lines.append("Ajouter : /reference <fait établi et sourcé>")
            return Reply("\n".join(lines))
        if len(text) < 15:
            return Reply("Fait trop court : formulez-le complètement, avec sa source si possible.")
        mid = self.memory.add("collective", "knowledge", text, title=truncate(text, 280, ""),
                              tags=["reference"], validated=True)
        self.audit.record(actor.label, "memory.reference.added", {"memory_id": mid, "chars": len(text)})
        return Reply(f"✅ Ajouté au référentiel validé ({mid}). Le vérificateur l'utilisera lorsque la "
                     "demande d'une mission s'y rapporte.")

    def cmd_validate(self, arg: str, actor: Actor) -> Reply:
        n = self.manager.validate_report(arg.strip(), actor)
        return Reply(f"✅ {n} rapport(s) promu(s) en connaissance collective validée." if n
                     else "Aucun rapport trouvé pour cette mission.")
