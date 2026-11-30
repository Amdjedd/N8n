/* Console de supervision — grand workflow global (ADR-019).
 * Moteur de graphe SVG sans dépendance externe : zoom/déplacement, mini-carte,
 * détails au clic, trace d'exécution réelle (événements relus depuis l'orchestrateur).
 * Sécurité : aucune injection de HTML ; textContent uniquement (contenus de modèles = non fiables).
 */
(() => {
  "use strict";
  const NS = "http://www.w3.org/2000/svg";
  const NODE_W = 200, NODE_H = 78, MODEL_W = 180;
  const STATUS = {
    active: { label: "ACTIF", color: "--ok" }, inactive: { label: "INACTIF", color: "--off" },
    error: { label: "ERREUR", color: "--err" }, unknown: { label: "INCONNU", color: "--unk" },
    planned: { label: "NON IMPLÉMENTÉ", color: "--plan" },
  };
  const KIND_GLYPH = { external: "EXT", service: "SVC", module: "PY", store: "DB", agent: "AG", model: "LLM",
    workflow: "n8n", script: "PS", control: "CTL" };
  const EDGE_KINDS = { flow: "flux principal", data: "données / lecture", control: "contrôle",
    error: "erreur / refus", loop: "boucle (correction, reconsultation)", question: "question inter-agents",
    challenge: "contestation" };
  const $ = (id) => document.getElementById(id);
  const css = (v) => getComputedStyle(document.documentElement).getPropertyValue(v).trim();

  const state = {
    token: null, topo: null, nodes: new Map(), edges: new Map(), view: { x: 0, y: 0, k: 0.4 },
    missions: [], missionId: null, trace: null, cursor: -1, playing: null, selected: null,
    timers: [], lastTraceSig: "",
  };

  // ------------------------------------------------------------------ utilitaires DOM
  function el(tag, attrs = {}, parent = null, text = null) {
    const e = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (v === undefined || v === null) continue;
      if (k === "style") e.style.cssText = v; else e.setAttribute(k, v);  // CSSOM : compatible CSP
    }
    if (text !== null) e.textContent = text;
    if (parent) parent.appendChild(e);
    return e;
  }
  function h(tag, attrs = {}, parent = null, text = null) {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (v === undefined || v === null) continue;
      if (k === "class") e.className = v; else if (k === "style") e.style.cssText = v; else e.setAttribute(k, v);
    }
    if (text !== null) e.textContent = text;
    if (parent) parent.appendChild(e);
    return e;
  }
  function clear(node) { while (node.firstChild) node.removeChild(node.firstChild); }
  function fmtTime(iso) {
    if (!iso) return "";
    const d = new Date(iso.endsWith("Z") || /[+-]\d\d:\d\d$/.test(iso) ? iso : iso + "Z");
    return isNaN(d) ? iso : d.toLocaleTimeString("fr-FR", { hour12: false });
  }
  function fmtDate(iso) {
    if (!iso) return "";
    const d = new Date(iso.endsWith("Z") || /[+-]\d\d:\d\d$/.test(iso) ? iso : iso + "Z");
    return isNaN(d) ? iso : d.toLocaleString("fr-FR", { hour12: false });
  }
  function truncate(s, n) { s = String(s ?? ""); return s.length > n ? s.slice(0, n - 1) + "…" : s; }

  // ------------------------------------------------------------------ API
  async function api(path) {
    const r = await fetch(path, { headers: { Authorization: "Bearer " + state.token }, cache: "no-store" });
    if (r.status === 401 || r.status === 503) { logout(r.status === 503 ? "Jeton non configuré côté serveur." : "Jeton refusé."); throw new Error("auth"); }
    if (!r.ok) throw new Error(path + " : HTTP " + r.status);
    return r.json();
  }

  // ------------------------------------------------------------------ authentification
  function getToken() { try { return sessionStorage.getItem("aiorg.token"); } catch { return null; } }
  function setToken(t) { try { sessionStorage.setItem("aiorg.token", t); } catch { /* onglet privé */ } }
  function logout(msg) {
    try { sessionStorage.removeItem("aiorg.token"); } catch { /* ignore */ }
    state.token = null;
    state.timers.forEach(clearInterval); state.timers = [];
    $("login").hidden = false;
    const err = $("loginError");
    if (msg) { err.textContent = msg; err.hidden = false; } else err.hidden = true;
    $("token").focus();
  }
  $("loginForm").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    state.token = $("token").value.trim();
    $("token").value = "";
    try { await api("/ui/api/missions?limit=1"); } catch { return; }
    setToken(state.token);
    $("login").hidden = true;
    start();
  });
  $("logout").addEventListener("click", () => logout());

  // ------------------------------------------------------------------ thème
  function applyTheme(t) {
    document.documentElement.dataset.theme = t;
    try { localStorage.setItem("aiorg.theme", t); } catch { /* ignore */ }
    if (state.topo) { renderLegend(); }
  }
  $("theme").addEventListener("click", () =>
    applyTheme(document.documentElement.dataset.theme === "dark" ? "light" : "dark"));
  try { const t = localStorage.getItem("aiorg.theme"); if (t) document.documentElement.dataset.theme = t; } catch { /* ignore */ }

  // ------------------------------------------------------------------ géométrie
  function size(n) { return { w: n.kind === "model" ? MODEL_W : NODE_W, h: NODE_H }; }
  function center(n) { const s = size(n); return { x: n.x + s.w / 2, y: n.y + s.h / 2 }; }
  function edgePath(e) {
    const s = state.nodes.get(e.source), t = state.nodes.get(e.target);
    if (!s || !t) return null;
    const ss = size(s), ts = size(t), sc = center(s), tc = center(t);
    let p0, p3, c1, c2;
    if (e.bend) {
      const up = e.bend < 0;
      p0 = { x: sc.x, y: up ? s.y : s.y + ss.h };
      p3 = { x: tc.x, y: up ? t.y : t.y + ts.h };
      const yc = (up ? Math.min(p0.y, p3.y) : Math.max(p0.y, p3.y)) + e.bend;
      c1 = { x: p0.x, y: yc }; c2 = { x: p3.x, y: yc };
    } else if (tc.x - sc.x > ss.w * 0.6) {
      p0 = { x: s.x + ss.w, y: sc.y }; p3 = { x: t.x, y: tc.y };
      const dx = Math.max(40, (p3.x - p0.x) / 2);
      c1 = { x: p0.x + dx, y: p0.y }; c2 = { x: p3.x - dx, y: p3.y };
    } else if (sc.x - tc.x > ss.w * 0.6) {
      p0 = { x: s.x, y: sc.y }; p3 = { x: t.x + ts.w, y: tc.y };
      const dx = Math.max(40, (p0.x - p3.x) / 2);
      c1 = { x: p0.x - dx, y: p0.y }; c2 = { x: p3.x + dx, y: p3.y };
    } else {
      const down = tc.y > sc.y;
      p0 = { x: sc.x, y: down ? s.y + ss.h : s.y }; p3 = { x: tc.x, y: down ? t.y : t.y + ts.h };
      const dy = (p3.y - p0.y) / 2;
      c1 = { x: p0.x, y: p0.y + dy }; c2 = { x: p3.x, y: p3.y - dy };
    }
    const d = `M${p0.x},${p0.y} C${c1.x},${c1.y} ${c2.x},${c2.y} ${p3.x},${p3.y}`;
    const m = { x: 0.125 * p0.x + 0.375 * c1.x + 0.375 * c2.x + 0.125 * p3.x,
                y: 0.125 * p0.y + 0.375 * c1.y + 0.375 * c2.y + 0.125 * p3.y };
    return { d, m };
  }
  function dynPath(sId, tId) {
    const s = state.nodes.get(sId), t = state.nodes.get(tId);
    if (!s || !t) return null;
    const ss = size(s), ts = size(t);
    const p0 = { x: s.x + ss.w, y: s.y + ss.h * 0.35 }, p3 = { x: t.x + ts.w, y: t.y + ts.h * 0.65 };
    const bulge = 70 + Math.abs(p3.y - p0.y) * 0.35;
    return `M${p0.x},${p0.y} C${p0.x + bulge},${p0.y} ${p3.x + bulge},${p3.y} ${p3.x},${p3.y}`;
  }

  // ------------------------------------------------------------------ rendu
  function markers() {
    const defs = $("defs"); clear(defs);
    for (const k of Object.keys(EDGE_KINDS)) {
      const m = el("marker", { id: "arrow-" + k, viewBox: "0 0 10 10", refX: 9, refY: 5, markerWidth: 7,
        markerHeight: 7, orient: "auto-start-reverse" }, defs);
      el("path", { d: "M0,0 L10,5 L0,10 z", fill: css("--" + (k === "answer" ? "question" : k)) || "#888" }, m);
    }
  }

  function render() {
    const topo = state.topo;
    state.nodes = new Map(topo.nodes.map((n) => [n.id, n]));
    state.edges = new Map(topo.edges.map((e) => [e.id, e]));
    markers();
    const gz = $("zones"), ge = $("edges"), gl = $("edgeLabels"), gn = $("nodes");
    [gz, ge, gl, gn].forEach(clear);
    for (const z of topo.zones) {
      const g = el("g", { class: "zone" }, gz);
      el("rect", { x: z.x, y: z.y, width: z.w, height: z.h, rx: 18 }, g);
      el("text", { x: z.x + 16, y: z.y + 28 }, g, z.label);
    }
    for (const e of topo.edges) {
      const p = edgePath(e); if (!p) continue;
      const g = el("g", { "data-edge": e.id }, ge);
      el("path", { d: p.d, class: "edge-hit" }, g);
      el("path", { d: p.d, class: `edge ${e.kind}`, "marker-end": `url(#arrow-${e.kind})`, id: "e:" + e.id }, g);
      g.addEventListener("click", (ev) => { ev.stopPropagation(); select({ type: "edge", id: e.id }); });
      const label = e.label || "";
      const cond = e.cond ? "si " + e.cond : "";
      if (label || cond) {
        const lg = el("g", { class: "elabel" + (cond && !label ? " cond" : ""), "data-label": e.id }, gl);
        const txt = truncate(label || cond, 42);
        const w = txt.length * 5.6 + 10;
        el("rect", { x: p.m.x - w / 2, y: p.m.y - 9, width: w, height: 16, rx: 4 }, lg);
        el("text", { x: p.m.x, y: p.m.y + 3, "text-anchor": "middle" }, lg, txt);
        lg.addEventListener("click", (ev) => { ev.stopPropagation(); select({ type: "edge", id: e.id }); });
      }
    }
    for (const n of topo.nodes) {
      const s = size(n);
      const st = STATUS[n.status] || STATUS.unknown;
      const g = el("g", { class: `node ${n.status} kind-${n.kind}`, transform: `translate(${n.x},${n.y})`,
        tabindex: 0, role: "button", "aria-label": `${n.label} : ${st.label}`, "data-node": n.id }, gn);
      el("rect", { class: "box", width: s.w, height: s.h, rx: 11 }, g);
      el("rect", { class: "bar", x: 0, y: 8, width: 4, height: s.h - 16, fill: css(st.color) }, g);
      el("rect", { class: "glyph-bg", x: 12, y: 12, width: 34, height: 20, rx: 5 }, g);
      el("text", { class: "glyph", x: 29, y: 26, "text-anchor": "middle" }, g, KIND_GLYPH[n.kind] || "•");
      el("text", { class: "title", x: 54, y: 27 }, g, truncate(n.label, n.kind === "model" ? 18 : 21));
      el("text", { class: "sub", x: 12, y: 50 }, g, truncate(n.sub, n.kind === "model" ? 28 : 32));
      el("circle", { cx: 18, cy: 65, r: 4, fill: css(st.color) }, g);
      el("text", { class: "state", x: 27, y: 69, fill: css(st.color) }, g, st.label);
      if (n.impl === "partial") el("text", { class: "badge", x: s.w - 10, y: 69, "text-anchor": "end" }, g, "NON VALIDÉ HP");
      const title = el("title", {}, g, `${n.label} — ${n.detail || ""}`);
      void title;
      g.addEventListener("click", (ev) => { ev.stopPropagation(); select({ type: "node", id: n.id }); });
      g.addEventListener("keydown", (ev) => { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); select({ type: "node", id: n.id }); } });
    }
    renderLegend();
    renderChips();
    renderMinimap();
    applyTrace();
    if (state.selected) showDetails();
  }

  function renderLegend() {
    const lg = $("legend"); clear(lg);
    const head = h("button", { class: "legend-toggle", "aria-expanded": String(!lg.classList.contains("collapsed")) }, lg,
      lg.classList.contains("collapsed") ? "Légende ▸" : "Légende ▾");
    head.addEventListener("click", () => { lg.classList.toggle("collapsed"); renderLegend(); });
    for (const [k, v] of Object.entries(STATUS)) {
      const r = h("div", { class: "row" }, lg);
      h("span", { class: "dot", style: `background:${css(v.color)}` }, r);
      h("span", {}, r, v.label.toLowerCase());
    }
    for (const [k, v] of Object.entries(EDGE_KINDS)) {
      if (k === "answer") continue;
      const r = h("div", { class: "row" }, lg);
      const s = document.createElementNS(NS, "svg"); r.appendChild(s);
      el("line", { x1: 0, y1: 4, x2: 26, y2: 4, class: `edge ${k}`, style: "opacity:1" }, s);
      h("span", {}, r, v);
    }
    const r = h("div", { class: "row" }, lg);
    h("span", { class: "dot", style: `background:${css("--accent")};box-shadow:0 0 6px ${css("--accent")}` }, r);
    h("span", {}, r, "activité réelle (trace)");
  }

  function renderChips() {
    const c = $("chips"); clear(c);
    const counts = { active: 0, error: 0, unknown: 0, inactive: 0, planned: 0 };
    for (const n of state.topo.nodes) counts[n.status] = (counts[n.status] || 0) + 1;
    const mk = (color, text) => { const ch = h("span", { class: "chip" }, c); h("span", { class: "dot", style: `background:${css(color)}` }, ch); h("span", {}, ch, text); };
    mk("--ok", `${counts.active} actifs`);
    if (counts.error) mk("--err", `${counts.error} en erreur`);
    mk("--unk", `${counts.unknown} inconnus`);
    mk("--off", `${counts.inactive} inactifs`);
    mk("--plan", `${counts.planned} non implémentés`);
    const llm = state.topo.llm_mode === "mock" ? "mode SIMULÉ (test)" : `mode ${state.topo.llm_mode}`;
    const ch = h("span", { class: "chip" }, c, llm);
    if (state.topo.llm_mode === "mock") ch.style.borderColor = css("--unk");
    h("span", { class: "chip muted" }, c, "statut " + fmtTime(new Date(state.topo.generated_at * 1000).toISOString()));
  }

  // ------------------------------------------------------------------ vue (zoom / déplacement)
  function bounds() {
    let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    for (const z of state.topo.zones) { x0 = Math.min(x0, z.x); y0 = Math.min(y0, z.y); x1 = Math.max(x1, z.x + z.w); y1 = Math.max(y1, z.y + z.h); }
    return { x0: x0 - 20, y0: y0 - 20, x1: x1 + 20, y1: y1 + 20 };
  }
  function applyView() {
    const v = state.view;
    $("viewport").setAttribute("transform", `translate(${v.x},${v.y}) scale(${v.k})`);
    updateMinimapView();
  }
  function fit() {
    const b = bounds(), r = $("canvas").getBoundingClientRect();
    const k = Math.min(r.width / (b.x1 - b.x0), r.height / (b.y1 - b.y0));
    state.view = { k, x: (r.width - (b.x1 - b.x0) * k) / 2 - b.x0 * k, y: (r.height - (b.y1 - b.y0) * k) / 2 - b.y0 * k };
    applyView();
  }
  function zoomAt(f, cx, cy) {
    const v = state.view, k = Math.min(2.5, Math.max(0.12, v.k * f));
    v.x = cx - (cx - v.x) * (k / v.k); v.y = cy - (cy - v.y) * (k / v.k); v.k = k; applyView();
  }
  function centerOn(id, k = 0.9) {
    const n = state.nodes.get(id); if (!n) return;
    const r = $("canvas").getBoundingClientRect(), c = center(n);
    state.view = { k, x: r.width / 2 - c.x * k, y: r.height / 2 - c.y * k }; applyView();
  }
  (function interactions() {
    const svg = $("canvas");
    svg.addEventListener("wheel", (ev) => {
      ev.preventDefault();
      const r = svg.getBoundingClientRect();
      zoomAt(Math.exp(-ev.deltaY * 0.0015), ev.clientX - r.left, ev.clientY - r.top);
    }, { passive: false });
    let drag = null;
    svg.addEventListener("pointerdown", (ev) => {
      if (ev.target.closest(".node") || ev.target.closest("[data-edge]") || ev.target.closest(".elabel")) return;
      drag = { x: ev.clientX, y: ev.clientY, vx: state.view.x, vy: state.view.y, moved: false };
      svg.setPointerCapture(ev.pointerId); svg.classList.add("panning");
    });
    svg.addEventListener("pointermove", (ev) => {
      if (!drag) return;
      const dx = ev.clientX - drag.x, dy = ev.clientY - drag.y;
      if (Math.abs(dx) + Math.abs(dy) > 3) drag.moved = true;
      state.view.x = drag.vx + dx; state.view.y = drag.vy + dy; applyView();
    });
    svg.addEventListener("pointerup", (ev) => {
      if (drag && !drag.moved) select(null);
      drag = null; svg.classList.remove("panning");
      try { svg.releasePointerCapture(ev.pointerId); } catch { /* ignore */ }
    });
    $("zoomIn").addEventListener("click", () => { const r = svg.getBoundingClientRect(); zoomAt(1.25, r.width / 2, r.height / 2); });
    $("zoomOut").addEventListener("click", () => { const r = svg.getBoundingClientRect(); zoomAt(0.8, r.width / 2, r.height / 2); });
    $("fit").addEventListener("click", fit);
    window.addEventListener("resize", () => { if (state.topo) fit(); });
    document.addEventListener("keydown", (ev) => {
      if (ev.target.matches("input, select, textarea")) return;
      const r = svg.getBoundingClientRect();
      if (ev.key === "+" || ev.key === "=") zoomAt(1.25, r.width / 2, r.height / 2);
      else if (ev.key === "-") zoomAt(0.8, r.width / 2, r.height / 2);
      else if (ev.key === "0") fit();
      else if (ev.key === "Escape") select(null);
      else if (ev.key === "ArrowRight") step(1);
      else if (ev.key === "ArrowLeft") step(-1);
    });
    $("search").addEventListener("keydown", (ev) => {
      if (ev.key !== "Enter") return;
      const q = ev.target.value.trim().toLowerCase(); if (!q) return;
      const n = state.topo.nodes.find((x) => (x.label + " " + x.sub + " " + x.id).toLowerCase().includes(q));
      if (n) { centerOn(n.id); select({ type: "node", id: n.id }); }
    });
    $("panelClose").addEventListener("click", () => select(null));
  })();

  // ------------------------------------------------------------------ mini-carte
  function renderMinimap() {
    const mm = $("minimap"); clear(mm);
    const b = bounds();
    mm.setAttribute("viewBox", `${b.x0} ${b.y0} ${b.x1 - b.x0} ${b.y1 - b.y0}`);
    mm.setAttribute("preserveAspectRatio", "xMidYMid meet");
    for (const z of state.topo.zones) el("rect", { x: z.x, y: z.y, width: z.w, height: z.h, fill: "none", stroke: css("--zone-line"), "stroke-width": 8 }, mm);
    for (const n of state.topo.nodes) {
      const s = size(n);
      el("rect", { x: n.x, y: n.y, width: s.w, height: s.h, rx: 10, fill: css((STATUS[n.status] || STATUS.unknown).color), opacity: 0.55, "data-mm": n.id }, mm);
    }
    el("rect", { id: "mmView", fill: "none", stroke: css("--accent"), "stroke-width": 14 }, mm);
    mm.onclick = (ev) => {
      const pt = mm.createSVGPoint(); pt.x = ev.clientX; pt.y = ev.clientY;
      const p = pt.matrixTransform(mm.getScreenCTM().inverse());
      const r = $("canvas").getBoundingClientRect(), k = state.view.k;
      state.view.x = r.width / 2 - p.x * k; state.view.y = r.height / 2 - p.y * k; applyView();
    };
    updateMinimapView();
  }
  function updateMinimapView() {
    const v = document.getElementById("mmView"); if (!v) return;
    const r = $("canvas").getBoundingClientRect(), k = state.view.k;
    v.setAttribute("x", -state.view.x / k); v.setAttribute("y", -state.view.y / k);
    v.setAttribute("width", r.width / k); v.setAttribute("height", r.height / k);
  }

  // ------------------------------------------------------------------ sélection et détails
  function select(sel) {
    state.selected = sel;
    document.querySelectorAll(".node.selected, .edge.selected").forEach((x) => x.classList.remove("selected"));
    if (sel?.type === "node") document.querySelector(`[data-node="${CSS.escape(sel.id)}"]`)?.classList.add("selected");
    if (sel?.type === "edge") document.getElementById("e:" + sel.id)?.classList.add("selected");
    showDetails();
  }
  function eventsFor(sel) {
    if (!state.trace || !sel) return [];
    const evs = state.trace.events.slice(0, state.cursor + 1);
    if (sel.type === "node") return evs.filter((e) => e.nodes.includes(sel.id) || e.dyn.some((d) => d.source === sel.id || d.target === sel.id));
    return evs.filter((e) => e.edges.some((x) => x.id === sel.id));
  }
  function showDetails() {
    const body = $("panelBody"); clear(body);
    const sel = state.selected;
    if (!sel || !state.topo) {
      $("panelTitle").textContent = "Détails";
      h("p", { class: "muted" }, body, "Cliquez sur un bloc ou une connexion pour afficher son rôle, le code correspondant, son état réel et son activité dans la mission sélectionnée.");
      return;
    }
    if (sel.type === "node") {
      const n = state.nodes.get(sel.id); if (!n) return;
      $("panelTitle").textContent = n.label;
      const st = STATUS[n.status] || STATUS.unknown;
      const p = h("p", {}, body);
      const pill = h("span", { class: "pill", style: `color:${css(st.color)}` }, p, st.label);
      void pill;
      if (n.impl !== "implemented") h("span", { class: "pill", style: `color:${css("--plan")};margin-left:6px` }, p, n.impl === "planned" ? "non implémenté" : "non validé sur le HP / désactivé");
      h("p", {}, body, n.detail || "");
      h("h3", {}, body, "Rôle");
      h("p", {}, body, n.desc);
      const dl = h("dl", { class: "kv" }, body);
      const kv = (k, v) => { h("dt", {}, dl, k); h("dd", {}, dl, v); };
      kv("Identifiant", n.id); kv("Type", n.kind); kv("Zone", n.zone); kv("Sous-titre", n.sub);
      for (const [k, v] of Object.entries(n.metrics || {})) kv(k, Array.isArray(v) ? v.join(", ") : String(v));
      if (n.code?.length) {
        h("h3", {}, body, "Code et fichiers réels");
        const refs = h("div", { class: "refs" }, body);
        n.code.forEach((c) => h("code", {}, refs, c.replace(/^py:/, "").replace(/^file:/, "📄 ")));
      }
      if (n.steps?.length) {
        h("h3", {}, body, "Sous-processus");
        const ol = h("ol", {}, body); n.steps.forEach((s) => h("li", {}, ol, s));
      }
      const ins = state.topo.edges.filter((e) => e.target === n.id), outs = state.topo.edges.filter((e) => e.source === n.id);
      if (ins.length + outs.length) {
        h("h3", {}, body, "Connexions");
        const ul = h("ul", {}, body);
        ins.forEach((e) => h("li", {}, ul, `← ${state.nodes.get(e.source)?.label} ${e.label ? "· " + e.label : ""}`));
        outs.forEach((e) => h("li", {}, ul, `→ ${state.nodes.get(e.target)?.label} ${e.label ? "· " + e.label : ""}${e.cond ? " (si " + e.cond + ")" : ""}`));
      }
    } else {
      const e = state.edges.get(sel.id); if (!e) return;
      $("panelTitle").textContent = "Connexion";
      const dl = h("dl", { class: "kv" }, body);
      const kv = (k, v) => { h("dt", {}, dl, k); h("dd", {}, dl, v); };
      kv("De", state.nodes.get(e.source)?.label || e.source);
      kv("Vers", state.nodes.get(e.target)?.label || e.target);
      kv("Rôle", e.label || "—"); kv("Type", EDGE_KINDS[e.kind] || e.kind);
      if (e.cond) kv("Condition", e.cond);
      if (e.events?.length) kv("Événements", e.events.join(", "));
    }
    const evs = eventsFor(sel);
    h("h3", {}, body, state.trace ? `Activité réelle · mission ${state.trace.mission.id}` : "Activité réelle");
    if (!evs.length) { h("p", { class: "muted" }, body, state.trace ? "Aucun événement jusqu'au curseur." : "Sélectionnez une mission."); return; }
    const ul = h("ul", { class: "activity" }, body);
    evs.slice(-40).reverse().forEach((e) => {
      const li = h("li", { class: e.error ? "err" : "" }, ul);
      h("div", { class: "t" }, li, `${fmtTime(e.ts)} · ${e.type}${e.model ? " · " + e.model : ""}`);
      h("div", {}, li, e.title);
      if (e.detail) h("div", { class: "d" }, li, truncate(e.detail, 400));
    });
  }

  // ------------------------------------------------------------------ trace d'exécution
  function applyTrace() {
    document.querySelectorAll(".node.touched, .node.current, .edge.touched, .edge.current, .edge.rev")
      .forEach((x) => x.classList.remove("touched", "current", "rev"));
    const gd = $("dynEdges"); clear(gd);
    const tr = state.trace; if (!tr) { renderEvents(); return; }
    const played = tr.events.slice(0, state.cursor + 1);
    const recent = played.slice(-3);
    const dynSeen = new Map();
    for (const e of played) {
      e.nodes.forEach((id) => document.querySelector(`[data-node="${CSS.escape(id)}"]`)?.classList.add("touched"));
      e.edges.forEach((x) => document.getElementById("e:" + x.id)?.classList.add("touched"));
      e.dyn.forEach((d) => dynSeen.set(`${d.source}|${d.target}|${d.kind}`, { ...d, seq: e.seq }));
    }
    for (const e of recent) {
      e.nodes.forEach((id) => document.querySelector(`[data-node="${CSS.escape(id)}"]`)?.classList.add("current"));
      e.edges.forEach((x) => { const p = document.getElementById("e:" + x.id); if (p) { p.classList.add("current"); if (x.rev) p.classList.add("rev"); } });
    }
    const recentSeq = new Set(recent.map((e) => e.seq));
    for (const d of dynSeen.values()) {
      const path = dynPath(d.source, d.target); if (!path) continue;
      const kind = d.kind === "answer" ? "question" : d.kind;
      el("path", { d: path, class: `edge ${kind} touched${recentSeq.has(d.seq) ? " current" : ""}`, "marker-end": `url(#arrow-${kind})` }, gd);
    }
    renderEvents();
    if (state.selected) showDetails();
  }

  function renderEvents() {
    const ol = $("events"); clear(ol);
    const tr = state.trace;
    const info = $("missionInfo"); clear(info);
    if (!tr) { info.textContent = "Aucune mission sélectionnée."; $("cursorInfo").textContent = ""; return; }
    const m = tr.mission, u = m.usage || {};
    const v = m.verification;
    h("strong", {}, info, `${m.id} · ${m.status}`);
    info.appendChild(document.createTextNode(` · ${m.mode} · ${truncate(m.title, 80)} · ${u.llm_calls ?? 0} appels · ${u.elapsed_s ?? "?"} s`));
    if (v) {
      const sp = h("span", { class: "pill", style: `margin-left:8px;color:${css(v.verdict === "conforme" ? "--ok" : v.verdict === "négatif" ? "--err" : "--unk")}` }, info, `vérification : ${v.status} · ${v.verdict}`);
      void sp;
    }
    tr.events.forEach((e, i) => {
      const li = h("li", { class: (i > state.cursor ? "future " : "") + (i === state.cursor ? "cur " : "") + (e.error ? "err" : "") }, ol);
      h("span", { class: "ts" }, li, fmtTime(e.ts));
      h("span", { class: "ty" }, li, e.type);
      h("span", { class: "ti" }, li, e.title + (e.model ? ` · ${e.model}` : ""));
      li.title = e.detail || e.title;
      li.addEventListener("click", () => { stopPlay(); state.cursor = i; $("live").checked = false; applyTrace(); if (e.nodes[0]) select({ type: "node", id: e.nodes[e.nodes.length - 1] }); });
    });
    $("cursorInfo").textContent = `${Math.max(0, state.cursor + 1)} / ${tr.events.length} événements`;
    const cur = ol.querySelector(".cur"); if (cur) cur.scrollIntoView({ block: "nearest" });
  }

  function step(d) {
    if (!state.trace) return;
    stopPlay(); $("live").checked = false;
    state.cursor = Math.max(-1, Math.min(state.trace.events.length - 1, state.cursor + d));
    applyTrace();
  }
  function stopPlay() { if (state.playing) { clearInterval(state.playing); state.playing = null; $("play").textContent = "▶"; } }
  $("prev").addEventListener("click", () => step(-1));
  $("next").addEventListener("click", () => step(1));
  $("first").addEventListener("click", () => { step(-1e9); });
  $("last").addEventListener("click", () => { stopPlay(); if (state.trace) { state.cursor = state.trace.events.length - 1; applyTrace(); } });
  $("play").addEventListener("click", () => {
    if (!state.trace) return;
    if (state.playing) { stopPlay(); return; }
    $("live").checked = false;
    if (state.cursor >= state.trace.events.length - 1) state.cursor = -1;
    $("play").textContent = "⏸";
    state.playing = setInterval(() => {
      if (state.cursor >= state.trace.events.length - 1) { stopPlay(); return; }
      state.cursor += 1; applyTrace();
    }, 700);
  });

  async function loadTrace(keepCursor) {
    if (!state.missionId) { state.trace = null; applyTrace(); return; }
    const tr = await api(`/ui/api/missions/${encodeURIComponent(state.missionId)}/trace`);
    const sig = tr.mission.status + ":" + tr.events.length;
    if (keepCursor && sig === state.lastTraceSig) return;
    const atEnd = !state.trace || state.cursor >= state.trace.events.length - 1;
    state.trace = tr; state.lastTraceSig = sig;
    if (!keepCursor || $("live").checked || atEnd) state.cursor = tr.events.length - 1;
    applyTrace();
  }

  async function loadMissions() {
    const ms = await api("/ui/api/missions?limit=30");
    state.missions = ms;
    const sel = $("mission"), cur = sel.value;
    clear(sel);
    h("option", { value: "" }, sel, "— aucune —");
    for (const m of ms) h("option", { value: m.id }, sel, `${m.id} · ${m.status} · ${truncate(m.title, 46)}`);
    if ($("live").checked && ms[0] && state.missionId !== ms[0].id) {
      state.missionId = ms[0].id; sel.value = ms[0].id; await loadTrace(false); return;
    }
    sel.value = state.missionId || cur || "";
  }
  $("mission").addEventListener("change", async (ev) => {
    stopPlay(); state.missionId = ev.target.value || null; $("live").checked = false; await loadTrace(false);
  });
  $("live").addEventListener("change", async () => { if ($("live").checked) { stopPlay(); await loadMissions(); await loadTrace(false); } });

  async function loadTopology(force) {
    try {
      state.topo = await api("/ui/api/topology" + (force ? "?force=true" : ""));
      $("banner").hidden = true;
      render();
    } catch (err) {
      if (String(err.message) !== "auth") { $("banner").textContent = "Orchestrateur injoignable : " + err.message; $("banner").hidden = false; }
    }
  }

  async function start() {
    await loadTopology(true);
    if (!state.topo) return;
    fit();
    await loadMissions().catch(() => {});
    state.timers.push(setInterval(() => loadTopology(false), 15000));
    state.timers.push(setInterval(() => loadMissions().catch(() => {}), 10000));
    state.timers.push(setInterval(() => {
      if (!state.trace) return;
      const running = ["pending", "running"].includes(state.trace.mission.status);
      if (running || $("live").checked) loadTrace(true).catch(() => {});
    }, 3000));
  }

  state.token = getToken();
  if (state.token) { $("login").hidden = true; start(); } else logout();
})();
