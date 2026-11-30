"use strict";
// Infra Monitor page. All server data is written with textContent (never as markup).

let lang = "en";
try { lang = localStorage.getItem("im_lang") || (navigator.language || "en").slice(0, 2); } catch (e) { /* storage blocked */ }
if (!I18N[lang]) lang = "en";

let csrf = "";
let view = "overview";
let current = null;      // payload for server page
let timer = null;
const $ = (id) => document.getElementById(id);

function t(key) { return (I18N[lang] && I18N[lang][key]) || I18N.en[key] || key; }

function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  if (tag === "button") el.type = "button";
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "text") el.textContent = v;
    else if (k === "i18n") { el.dataset.i18n = v; el.textContent = t(v); }
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat()) {
    if (kid === null || kid === undefined || kid === false) continue;
    el.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
  }
  return el;
}

const SVGNS = "http://www.w3.org/2000/svg";
const ICONS = {
  check: ["M5 12l5 5 9-10"], x: ["M6 6l12 12", "M18 6L6 18"], minus: ["M6 12h12"],
  clock: ["M3 12a9 9 0 1018 0 9 9 0 10-18 0", "M12 7v5l3 2"],
  refresh: ["M20 11a8 8 0 10-2.3 5.7", "M20 4v7h-7"],
  alert: ["M3 12a9 9 0 1018 0 9 9 0 10-18 0", "M12 8v5", "M12 16h.01"],
  warn: ["M12 3l10 18H2z", "M12 10v4", "M12 17h.01"],
};

function icon(name) {
  const svg = document.createElementNS(SVGNS, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("class", "ico");
  svg.setAttribute("aria-hidden", "true");
  svg.setAttribute("focusable", "false");
  for (const d of ICONS[name] || []) {
    const p = document.createElementNS(SVGNS, "path");
    p.setAttribute("d", d);
    svg.append(p);
  }
  return svg;
}

function applyLang() {
  $("drawerClose").setAttribute("aria-label", t("close"));
  $("drawerClose").title = t("close");
  document.documentElement.lang = lang;
  document.documentElement.dir = lang === "ar" ? "rtl" : "ltr";
  document.title = t("appName");
  document.querySelectorAll("[data-i18n]").forEach((el) => { el.textContent = t(el.dataset.i18n); });
  $("langBtn").textContent = t("langSwitch");
}

function storeLang(l) {
  lang = l;
  try { localStorage.setItem("im_lang", l); } catch (e) { /* ignore */ }
  applyLang();
}

function formValues() {
  return [...$("main").querySelectorAll("input,select")].map((el) => (el.type === "checkbox" ? el.checked : el.value));
}

function restoreValues(vals) {
  const els = [...$("main").querySelectorAll("input,select")];
  if (els.length !== vals.length) return;
  els.forEach((el, i) => { if (el.type === "checkbox") el.checked = vals[i]; else el.value = vals[i]; });
}

function setLang(l) {
  storeLang(l);
  if (authed && view === "addserver") { renderNav(true); return; } // labels update in place; keep the join command and poll
  const vals = formValues();
  if (authed) render(); else renderAuth();
  restoreValues(vals);
  if (drawerKind && drawerSt) paintDrawer(drawerSt);
}

// ---- API ----------------------------------------------------------------

class ApiError extends Error {
  constructor(status, detail) { super(detail); this.status = status; this.detail = detail; }
}

async function getCsrf() {
  const r = await fetch("/api/csrf", { credentials: "same-origin" });
  const d = await r.json();
  csrf = d.csrf;
  setupNeeded = !!d.setup_needed;
}

async function api(method, path, body) {
  const opts = { method, credentials: "same-origin", headers: {} };
  if (method !== "GET") {
    if (!csrf) await getCsrf();
    opts.headers["X-CSRF"] = csrf;
  }
  if (body !== undefined) { opts.headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(body); }
  let r;
  try { r = await fetch(path, opts); } catch (e) { throw new ApiError(0, t("errNetwork")); }
  let data = null;
  try { data = await r.json(); } catch (e) { /* no body */ }
  if (r.status === 403 && data && data.detail === "CSRF check failed") { csrf = ""; }
  if (!r.ok) {
    let d = data && data.detail;
    if (Array.isArray(d)) d = d.map((x) => x.msg).join("; ");
    throw new ApiError(r.status, typeof d === "string" ? d : String(r.status));
  }
  return data;
}

function toast(msg, bad) {
  const el = h("div", { class: "toast" + (bad ? " bad" : ""), text: msg });
  $("toast").append(el);
  setTimeout(() => el.remove(), bad ? 6000 : 2500);
}

function errText(e, map) {
  if (e.status === 401 && !map) return t("errLogin401");
  if (e.status === 429) return t("errTooMany");
  if (map && map[e.status]) return t(map[e.status]);
  if (e.status === 0) return e.detail;
  return t("errGeneric") + " " + e.detail;
}

async function guard(fn, map) {
  try { return await fn(); } catch (e) {
    if (!(e instanceof ApiError)) throw e;
    if (e.status === 401 && !map) { stopTimer(); await boot(); return undefined; }
    toast(errText(e, map), true);
    return undefined;
  }
}

// ---- helpers --------------------------------------------------------------

function fmtTime(ts) {
  if (!ts) return "";
  const d = new Date(ts);
  return isNaN(d) ? ts : d.toLocaleString(lang === "ar" ? "ar" : "en-GB", { hour12: false });
}

function dialog(build) {
  const dlg = $("dlg");
  dlg.replaceChildren();
  dlg.className = "";
  dlg.removeAttribute("aria-labelledby");
  const close = () => { if (dlg.open) dlg.close(); };
  dlg.append(...build(close));
  dlg.showModal();
}

function confirmDialog(title, body, onYes, danger) {
  dialog((close) => [
    h("h3", { text: title }),
    h("p", { text: body }),
    h("menu", {},
      h("button", { class: "btn secondary", text: t("cancel"), onclick: close }),
      h("button", { class: "btn" + (danger ? " danger" : ""), text: t("confirm"),
        onclick: async () => { close(); await onYes(); } })),
  ]);
}

function promptDialog(title, initial, onOk) {
  const input = h("input", { type: "text", value: initial, maxlength: "100" });
  dialog((close) => [
    h("h3", { text: title }), input,
    h("menu", {},
      h("button", { class: "btn secondary", text: t("cancel"), onclick: close }),
      h("button", { class: "btn", text: t("save"), onclick: async () => { close(); await onOk(input.value); } })),
  ]);
  input.focus();
}

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
  } catch (e) {
    const ta = h("textarea", { readonly: true }); // fallback for older browsers / insecure context
    ta.value = text;
    document.body.append(ta);
    ta.select();
    try { document.execCommand("copy"); } catch (e2) { /* ignore */ }
    ta.remove();
  }
  toast(t("copied"));
}

function cmdBox(label, command) {
  return h("div", { class: "box" },
    h("p", label.nodeType ? {} : { text: label }, label.nodeType ? label : null),
    h("div", { class: "cmd" },
      h("code", { text: command }),
      h("button", { class: "btn", i18n: "copy", onclick: () => copyText(command) })));
}

function field(labelKey, input) { return h("label", {}, h("span", { i18n: labelKey }), input); }

function stopTimer() { if (timer) { clearInterval(timer); timer = null; } }

// ---- nav ------------------------------------------------------------------

const VIEWS = [["overview", "navOverview"], ["servers", "navServers"], ["addserver", "navAddServer"],
  ["addcheck", "navAddCheck"], ["groups", "navGroups"], ["audit", "navAudit"]];

function renderNav(on) {
  const nav = $("nav");
  nav.replaceChildren();
  $("logoutBtn").classList.toggle("hidden", !on);
  if (!on) return;
  for (const [id, key] of VIEWS) {
    nav.append(h("button", { class: "tab" + (view === id || (view === "server" && id === "servers") ? " active" : ""), text: t(key),
      onclick: () => go(id) }));
  }
}

function go(v, payload) {
  stopTimer();
  view = v;
  current = payload || null;
  render();
}

function render() {
  stopTimer();
  const main = $("main");
  if (!authed) { renderNav(false); return; }
  renderNav(true);
  main.replaceChildren();
  const fn = { overview: pageOverview, servers: pageServers, server: pageServer, addserver: pageAddServer,
    addcheck: pageAddCheck, groups: pageGroups, audit: pageAudit }[view] || pageOverview;
  fn(main);
}

// ---- boot / setup / login ---------------------------------------------------

let authed = false;
let setupNeeded = false;

async function boot() {
  applyLang();
  const main = $("main");
  if (location.protocol === "http:") {
    renderNav(false);
    main.replaceChildren(h("div", { class: "box" }, httpNotice()));
    return undefined;
  }
  setupNeeded = false;
  await getCsrf().catch(() => {});
  try {
    await api("GET", "/api/status");
    authed = true;
    go("overview");
    return syncDrawer();
  } catch (e) {
    if (!(e instanceof ApiError) || e.status !== 401) {
      main.replaceChildren(h("p", { class: "err", text: e.detail || String(e) }));
      return undefined;
    }
  }
  authed = false;
  syncDrawer();
  renderNav(false);
  return renderAuth();
}

function renderAuth() {
  const main = $("main");
  return setupNeeded ? pageSetup(main) : pageLogin(main);
}

function httpNotice() {
  if (location.protocol !== "http:") return null;
  const link = (port) => "https://" + location.hostname + ":" + port + "/";
  const a = h("a", { href: link(8443), text: link(8443) });
  fetch("/health").then((r) => r.json()).then((j) => {
    if (Number.isInteger(j.https_port)) { a.href = link(j.https_port); a.textContent = a.href; }
  }).catch(() => {});
  return h("p", { class: "muted" }, t("httpNotice") + " ", a);
}

function pageSetup(main) {
  const name = h("input", { type: "text", maxlength: "100", autocomplete: "organization" });
  const pw = h("input", { type: "password", autocomplete: "new-password" });
  const sel = h("select", {}, h("option", { value: "en", text: "English" }), h("option", { value: "ar", text: "العربية" }));
  sel.value = lang;
  const err = h("p", { class: "err" });
  main.replaceChildren(h("div", { class: "box" },
    h("h2", { text: t("setupTitle") }), h("p", { text: t("setupIntro") }),
    field("orgName", name), field("password", pw), h("p", { class: "muted", text: t("passwordHint") }),
    field("language", sel), err,
    h("button", { class: "btn", text: t("createAdmin"), onclick: async () => {
      err.textContent = "";
      try {
        await api("POST", "/api/setup", { org_name: name.value, password: pw.value, lang: sel.value });
        storeLang(sel.value);
        await boot();
      } catch (e) {
        if (!(e instanceof ApiError)) throw e;
        err.textContent = e.status === 409 ? t("errAlreadySetup") : errText(e, {});
      }
    } })));
}

function pageLogin(main) {
  const pw = h("input", { type: "password", autocomplete: "current-password" });
  const err = h("p", { class: "err" });
  const submit = async () => {
    err.textContent = "";
    try { await api("POST", "/api/login", { password: pw.value }); await boot(); } catch (e) {
      if (!(e instanceof ApiError)) throw e;
      err.textContent = errText(e);
    }
  };
  pw.addEventListener("keydown", (ev) => { if (ev.key === "Enter") submit(); });
  main.replaceChildren(h("div", { class: "box" },
    h("h2", { text: t("loginTitle") }), field("password", pw), err,
    h("button", { class: "btn", text: t("login"), onclick: submit })));
}

// ---- overview ---------------------------------------------------------------

const GROUP_TAG = { ok: "stOk", warn: "stWarn", bad: "stBad", pending: "stPending", empty: "stEmpty" };

function serviceState(s) {
  if (!s.monitored) return "off";
  if (s.ok === null) return "pending";
  return s.ok ? "ok" : "bad";
}

function statusLine(s) {
  const st = serviceState(s);
  if (st === "off") return h("span", { class: "muted", text: t("notMonitored") });
  if (st === "pending") return h("span", { class: "muted", text: t("pending") });
  if (st === "ok") return h("span", { class: "muted", text: t("runningOk") + (s.since ? " - " + t("since") + " " + fmtTime(s.since) : "") });
  if (s.detail === "identity_changed") return h("span", { class: "bad-text", text: t("identityChanged") });
  return h("span", { class: "bad-text", text: t("downSince") + " " + fmtTime(s.since) + (s.detail ? " (" + s.detail + ")" : "") });
}

const BUCKETS = 48, DAY_MS = 24 * 3600 * 1000;

function historyStrip(hist) {
  const now = Date.now(), cells = new Array(BUCKETS).fill("none");
  for (const r of hist) {
    const i = Math.floor((new Date(r.ts).getTime() - (now - DAY_MS)) / (DAY_MS / BUCKETS));
    if (i < 0 || i >= BUCKETS) continue;
    if (!r.ok) cells[i] = "bad"; else if (cells[i] === "none") cells[i] = "ok";
  }
  return h("div", { class: "strip", role: "img", "aria-label": t("history24"), title: t("history24") },
    cells.map((c) => h("i", { class: c })));
}

// Status is always icon + text + colour, never colour alone.
function pill(cls, text, ic) {
  return h("span", { class: "pill" + (cls ? " " + cls : "") }, ic ? icon(ic) : null, text);
}

function statePill(st) {
  if (st === "ok") return pill("ok", t("stOk"), "check");
  if (st === "bad") return pill("bad", t("stBad"), "x");
  if (st === "pending") return pill("", t("pending"), "clock");
  return pill("", t("notMonitored"), "minus");
}

function groupLabel(s, groups) { return groups.some((g) => g.name === s.grp) ? s.grp : t("notSorted"); }

function serviceRow(s, groups, refresh) {
  const st = serviceState(s);
  const btns = h("div", { class: "rowbtns" });
  if (s.detail === "identity_changed" && s.server_id) {
    btns.append(h("button", { class: "btn small", text: t("rejoin"), onclick: () => doRejoin(s.server_id) }));
  }
  if ((s.kind === "systemd" || s.kind === "docker") && s.restart_allowed && s.monitored) {
    btns.append(restartButton(s, refresh));
  }
  if (s.kind === "tcp" || s.kind === "http") {
    btns.append(h("button", { class: "btn secondary small", text: t("rename"), onclick: () => promptDialog(
      t("renameTitle"), s.name,
      (v) => guard(async () => { await api("PATCH", "/api/services/" + s.id, { name: v }); refresh(); },
        { 422: "errCannotRename" })) }));
  }
  btns.append(h("button", { class: "btn secondary small", text: s.monitored ? t("monitorOff") : t("monitorOn"),
    onclick: () => guard(async () => { await api("PATCH", "/api/services/" + s.id, { monitored: !s.monitored }); refresh(); }) }));
  const move = h("select", { "aria-label": t("moveTo"), class: "small" });
  for (const g of groups) move.append(h("option", { value: g.name, text: g.name }));
  move.value = s.grp;
  move.addEventListener("change", () => guard(async () => {
    await api("PATCH", "/api/services/" + s.id, { grp: move.value }); refresh();
  }));
  btns.append(move);
  const showLine = st === "ok" || st === "bad";
  return h("tr", {},
    h("td", {}, h("b", { text: s.name })),
    h("td", { text: s.server || "" }),
    h("td", { text: groupLabel(s, groups) }),
    h("td", {}, statePill(st), showLine ? h("small", {}, statusLine(s)) : null),
    h("td", {}, s.monitored ? historyStrip(s.history || []) : null),
    h("td", {}, btns));
}

function servicesTable(list, groups, refresh) {
  return h("div", { class: "tablewrap" }, h("table", {},
    h("thead", {}, h("tr", {},
      ["colService", "colServer", "colGroup", "colStatus", "colHistory", "colActions"].map((k) => h("th", { text: t(k) })))),
    h("tbody", {}, list.map((s) => serviceRow(s, groups, refresh)))));
}

function bar(cls, pct) {
  const fill = h("i");
  fill.style.width = Math.max(0, Math.min(100, pct)) + "%";
  return h("div", { class: "bar " + cls }, fill);
}

function kpi(labelKey, value, suffix, pct, cls, left, right, valueCls) {
  return h("div", { class: "card" },
    h("div", { class: "label", text: t(labelKey) }),
    h("div", { class: "metric" + (valueCls ? " " + valueCls : "") }, String(value), suffix ? h("small", { text: suffix }) : null),
    pct === null ? null : bar(cls, pct),
    h("div", { class: "foot" }, h("span", { text: left }), h("span", { text: right })));
}

// Aggregate the services' own 24h history into hourly buckets: % of checks that passed.
function availability(services) {
  const N = 24, step = DAY_MS / N, start = Date.now() - DAY_MS;
  const tot = new Array(N).fill(0), up = new Array(N).fill(0);
  for (const s of services) {
    if (!s.monitored) continue;
    for (const r of s.history || []) {
      const i = Math.floor((new Date(r.ts).getTime() - start) / step);
      if (i < 0 || i >= N) continue;
      tot[i]++;
      if (r.ok) up[i]++;
    }
  }
  const sum = (a) => a.reduce((x, y) => x + y, 0);
  return { pcts: tot.map((n, i) => (n ? Math.round(up[i] * 1000 / n) / 10 : null)),
    avg: sum(tot) ? Math.round(sum(up) * 1000 / sum(tot)) / 10 : null, start, step };
}

function availabilityChart(services) {
  const a = availability(services);
  const chart = h("div", { class: "chart", role: "img", "aria-label": t("availability24") });
  a.pcts.forEach((p, i) => {
    const bucket = new Date(a.start + i * a.step).toLocaleTimeString(lang === "ar" ? "ar" : "en-GB",
      { hour: "2-digit", minute: "2-digit", hour12: false });
    const span = h("span", { class: p === null ? "none" : p >= 99 ? "" : p >= 90 ? "warn" : "bad",
      title: bucket + " - " + (p === null ? t("noData") : p + "%") });
    span.style.height = (p === null ? 4 : Math.max(p, 4)) + "%";
    chart.append(span);
  });
  return h("div", { class: "card" }, h("h3", { text: t("availability24") }), chart,
    h("div", { class: "foot" }, h("span", { text: t("availabilityAvg") }),
      h("span", { text: a.avg === null ? t("noData") : a.avg + "%" })));
}

// Resource alerts: one entry per server metric at or above the warn threshold.
function metricAlerts(st) {
  const th = st.thresholds || { warn: 75, crit: 90 };
  const out = [];
  for (const sv of st.servers) {
    const pairs = [["alertCpu", sv.cpu_pct], ["alertRam", sv.mem_total ? sv.mem_used * 100 / sv.mem_total : null],
      ["alertDisk", sv.disk_total ? sv.disk_used * 100 / sv.disk_total : null]];
    for (const [key, pct] of pairs) {
      if (pct === null || pct === undefined || pct < th.warn) continue;
      out.push({ server: sv.name, key, pct: Math.round(pct), crit: pct >= th.crit });
    }
  }
  return out.sort((a, b) => Number(b.crit) - Number(a.crit));
}

function serverStats(st, sv) {
  const mine = st.services.filter((s) => s.server_id === sv.id);
  const mon = mine.filter((s) => s.monitored);
  const known = mon.filter((s) => s.ok !== null);
  const down = known.filter((s) => !s.ok).length;
  const up = known.length - down;
  let cls = "ok", key = "stOk";
  if (!known.length) { cls = ""; key = "stPending"; }
  else if (down === known.length) { cls = "bad"; key = "stBad"; }
  else if (down) { cls = "warn"; key = "stWarn"; }
  return { total: mine.length, up, down, cls, key };
}

async function pageOverview(main) {
  const holder = h("div", {}, skeleton());
  main.append(holder, h("p", { class: "muted", text: t("autoRefresh") }));
  let last = null;
  const rerender = () => { if (last) holder.replaceChildren(overviewBody(last, refresh, rerender)); };
  const refresh = async () => {
    if (view !== "overview") return;
    let st;
    setBusy(true);
    try { st = await api("GET", "/api/status"); } catch (e) {
      setBusy(false);
      if (e instanceof ApiError && e.status === 401) { stopTimer(); authed = false; await boot(); }
      return;
    }
    setBusy(false);
    last = st;
    rerender();
    maybeOpenPicker(st);
  };
  await refresh();
  stopTimer();
  if (view === "overview") timer = setInterval(refresh, 15000);
}

function serverOnline(st, sv) {
  if (sv.metrics_at) return "on";
  const x = serverStats(st, sv);
  if (x.up > 0) return "on";
  return x.down > 0 ? "off" : "pending";
}

function fmtBytes(n) {
  const gb = n / 1073741824;
  if (gb >= 1024) return (gb / 1024).toFixed(1) + " TB";
  return (gb >= 100 ? Math.round(gb) : Math.round(gb * 10) / 10) + " GB";
}

function agoText(ts) {
  if (!ts) return t("noData");
  const sec = Math.max(0, Math.round((Date.now() - new Date(ts).getTime()) / 1000));
  if (sec < 90) return t("agoSec").replace("{n}", sec);
  if (sec < 5400) return t("agoMin").replace("{n}", Math.round(sec / 60));
  return t("agoHour").replace("{n}", Math.round(sec / 3600));
}

// Relative time that the page ticker keeps current without a re-render.
function agoEl(ts, prefix) {
  return h("span", { "data-ago": ts || "", "data-pre": prefix || "", text: (prefix || "") + agoText(ts) });
}

let lastUpdated = 0;

function tickAgo() {
  document.querySelectorAll("[data-pre]").forEach((el) => { el.textContent = el.dataset.pre + agoText(el.dataset.ago); });
  const u = $("updating");
  if (!u.dataset.busy) u.textContent = lastUpdated ? t("updatedAgo").replace("{ago}", agoText(new Date(lastUpdated).toISOString())) : "";
}

function setBusy(on) {
  const u = $("updating");
  if (on) { u.dataset.busy = "1"; u.replaceChildren(icon("refresh"), t("updating")); return; }
  delete u.dataset.busy;
  lastUpdated = Date.now();
  tickAgo();
}

function serverLastCheck(st, sv) {
  const stamps = st.services.filter((s) => s.server_id === sv.id && s.ts).map((s) => s.ts);
  if (sv.metrics_at) stamps.push(sv.metrics_at);
  return stamps.sort().pop() || null;
}

function metricRow(labelKey, pct, detail, th) {
  const has = pct !== null && pct !== undefined;
  const lvl = !has ? "" : pct >= th.crit ? "bad" : pct >= th.warn ? "warn" : "ok";
  return h("div", { class: "metricrow" },
    h("div", { class: "mtop" }, h("b", { text: t(labelKey) }),
      h("span", { class: "muted", text: has ? Math.round(pct) + "%" + (detail ? " · " + detail : "") : "—" })),
    bar(lvl, has ? pct : 0));
}

function serverCard(st, sv, th) {
  const on = serverOnline(st, sv);
  const memPct = sv.mem_total ? sv.mem_used * 100 / sv.mem_total : null;
  const diskPct = sv.disk_total ? sv.disk_used * 100 / sv.disk_total : null;
  const meta = [sv.host, t(TYPE_KEY[sv.type] || "type_linux"), sv.ncpu ? sv.ncpu + " " + t("vcpu") : null].filter(Boolean).join(" · ");
  return h("div", { class: "card server" },
    h("div", { class: "gtop" },
      h("div", {}, h("h3", {}, h("button", { class: "cardlink", "data-open": "server:" + sv.id, text: sv.name,
        onclick: (ev) => openDrawer("server", sv.id, ev.currentTarget) })),
      h("div", { class: "muted small-meta", text: meta })),
      on === "on" ? pill("ok", t("svOnline"), "check") : on === "off" ? pill("bad", t("svOffline"), "x") : pill("", t("stPending"), "clock")),
    metricRow("alertCpu", sv.cpu_pct, "", th),
    metricRow("alertRam", memPct, sv.mem_total ? fmtBytes(sv.mem_used) + " / " + fmtBytes(sv.mem_total) : "", th),
    metricRow("alertDisk", diskPct, sv.disk_total ? fmtBytes(sv.disk_used) + " / " + fmtBytes(sv.disk_total) : "", th),
    h("div", { class: "foot sfoot" },
      agoEl(serverLastCheck(st, sv), t("lastCheck") + ": "),
      h("span", { class: "rowbtns" },
        h("button", { class: "btn secondary small", text: t("details"), onclick: (ev) => openDrawer("server", sv.id, ev.currentTarget) }),
        h("button", { class: "btn secondary small", text: t("chooseServices"), onclick: () => openPicker(sv.id) }))));
}

const TYPE_KEY = { linux: "type_linux", database: "type_database", docker: "type_docker" };
const TAB_KEY = { all: "tab_all", linux: "tab_linux", database: "tab_database", docker: "tab_docker" };
const GROUP_SUB = { "Website": "subWebsite", "Proxy": "subProxy", "App servers": "subApp",
  "Members system": "subMembers", "Database": "subDatabase", "Messaging": "subMessaging",
  "Remote access": "subRemote", "Backups": "subBackups", "Servers": "subServers", "Containers": "subContainers" };

let serverFilter = "all";

function emptyState(text, ctaLabel, onCta) {
  return h("div", { class: "empty" }, h("p", { class: "muted", text }),
    h("button", { class: "btn", text: ctaLabel, onclick: onCta }));
}

function skeleton() {
  const cards = (n) => Array.from({ length: n }, () => h("div", { class: "card skelcard skel" }));
  return h("div", { "aria-busy": "true" }, h("span", { class: "sr", role: "status", text: t("loading") }),
    h("div", { class: "grid four" }, cards(4)), h("div", { class: "grid sgrid" }, cards(3)));
}

function serversSection(st, rerender) {
  const th = st.thresholds || { warn: 75, crit: 90 };
  const types = ["linux", "database", "docker"].filter((k) => st.servers.some((sv) => sv.type === k));
  if (serverFilter !== "all" && !types.includes(serverFilter)) serverFilter = "all";
  const tabs = h("div", { class: "ftabs", role: "tablist" });
  for (const k of ["all", ...types]) {
    tabs.append(h("button", { class: "tab" + (serverFilter === k ? " active" : ""), role: "tab",
      "aria-selected": serverFilter === k ? "true" : "false", text: t(TAB_KEY[k]),
      onclick: () => { serverFilter = k; rerender(); } }));
  }
  const list = st.servers.filter((sv) => serverFilter === "all" || sv.type === serverFilter);
  const grid = h("div", { class: "grid sgrid" }, list.map((sv) => serverCard(st, sv, th)));
  return h("section", {},
    h("div", { class: "sechead" }, h("div", {}, h("h2", { text: t("navServers") }), h("p", { class: "muted", text: t("serversSub") }))),
    types.length > 1 ? tabs : null,
    st.servers.length ? grid : emptyState(t("noServers") + " " + t("emptyServersNext"), t("navAddServer"), () => go("addserver")));
}

function restartButton(s, refresh) {
  return h("button", { class: "btn secondary small", text: t("restart"), onclick: () => confirmDialog(
    t("restartTitle"), t("restartBody") + " " + s.name,
    () => guard(async () => { await api("POST", "/api/restart/" + s.id); toast(t("restartDone")); refresh(); },
      { 403: "errRestart403", 404: "errRestart404", 502: "errRestart502" })) });
}

// "18080→8080" for each published container port (empty when unknown or nothing is published).
function portsLine(s) {
  const seen = new Set();
  for (const p of (s.docker && s.docker.ports) || []) {
    if (!p.host) continue;
    seen.add(p.host.slice(p.host.lastIndexOf(":") + 1) + "\u2192" + p.container.split("/")[0]);
  }
  return [...seen].join(", ");
}

function fmtUptime(started) {
  const sec = Math.max(0, Math.round((Date.now() - new Date(started).getTime()) / 1000));
  const d = Math.floor(sec / 86400), hr = Math.floor(sec % 86400 / 3600), m = Math.floor(sec % 3600 / 60);
  const parts = [];
  if (d) parts.push(t("durD").replace("{n}", d));
  if (d || hr) parts.push(t("durH").replace("{n}", hr));
  parts.push(t("durM").replace("{n}", m));
  return parts.join(" ");
}

function dockerSection(s) {
  const dk = s.docker;
  if (!dk) return dsec("dockerDetails", h("p", { class: "muted", text: t("dockerNoInfo") }));
  const running = dk.state === "running";
  const ports = (dk.ports || []).map((p) => p.container + " \u2192 " + (p.host || "\u2014"));
  return dsec("dockerDetails", facts([
    ["dockerImage", dk.image || "\u2014"],
    ["dockerState", [dk.state, dk.health].filter(Boolean).join(" \u00b7 ") || "\u2014"],
    ["dockerPorts", ports.length ? h("span", { dir: "ltr", text: ports.join(", ") }) : "\u2014"],
    ["dockerStarted", dk.started ? fmtTime(dk.started) : "\u2014"],
    ["dockerUptime", running && dk.started ? fmtUptime(dk.started) : "\u2014"],
    ["dockerRestarts", dk.restarts === null || dk.restarts === undefined ? "\u2014" : String(dk.restarts)]]));
}

function catRow(s, refresh) {
  const stt = serviceState(s);
  const meta = [s.server, s.port ? ":" + s.port : s.kind, portsLine(s)].filter(Boolean).join(" · ");
  const btns = h("div", { class: "rowbtns" });
  if (s.detail === "identity_changed" && s.server_id) {
    btns.append(h("button", { class: "btn small", text: t("rejoin"), onclick: () => doRejoin(s.server_id) }));
  }
  if ((s.kind === "systemd" || s.kind === "docker") && s.restart_allowed && s.monitored) btns.append(restartButton(s, refresh));
  return h("div", { class: "svc" },
    h("div", { class: "n" }, h("b", {}, h("button", { class: "cardlink", "data-open": "service:" + s.id, text: s.name,
      onclick: (ev) => openDrawer("service", s.id, ev.currentTarget) })), h("small", { class: "muted", text: meta })),
    btns.children.length ? btns : null, statePill(stt));
}

function categoriesSection(st, refresh) {
  const grid = h("div", { class: "grid cgrid" });
  for (const g of st.groups) {
    const members = st.services.filter((s) => s.grp === g.name && s.monitored);
    if (!members.length) continue;
    const gup = members.filter((s) => s.ok === true).length;
    const gcls = g.state === "ok" ? "ok" : g.state === "bad" ? "bad" : g.state === "warn" ? "warn" : "";
    const card = h("div", { class: "card cat" },
      h("div", { class: "gtop" },
        h("div", {}, h("h3", { text: g.name }), GROUP_SUB[g.name] ? h("div", { class: "muted small-meta", text: t(GROUP_SUB[g.name]) }) : null),
        pill(gcls, gup + "/" + members.length)),
      members.map((s) => catRow(s, refresh)));
    if ((g.state === "bad" || g.state === "warn") && g.fix_text) {
      card.append(h("p", { class: "fix" }, h("b", { text: t("fixLabel") + " " }), g.fix_text));
    }
    grid.append(card);
  }
  const loose = st.services.filter((s) => s.monitored && !st.groups.some((g) => g.name === s.grp));
  if (loose.length) {
    grid.append(h("div", { class: "card cat" }, h("div", { class: "gtop" }, h("h3", { text: t("notSorted") }),
      pill("", loose.length + " " + t("services"))), loose.map((s) => catRow(s, refresh))));
  }
  return h("section", {},
    h("div", { class: "sechead" }, h("div", {}, h("h2", { text: t("servicesByCategory" ) }), h("p", { class: "muted", text: t("servicesByCategorySub") }))),
    grid.children.length ? grid : emptyState(t("nothingYet") + ". " + t("emptyServicesNext"),
      st.servers.length ? t("chooseServices") : t("navAddServer"),
      () => (st.servers.length ? openPicker(st.servers[0].id) : go("addserver"))));
}

function alertsSection(monitored, groups, alerts) {
  const items = [];
  for (const s of monitored.filter((x) => x.ok === false)) {
    const g = groups.find((x) => x.name === s.grp);
    items.push(h("div", { class: "card alertcard" }, h("span", { class: "aglyph bad" }, icon("alert")),
      h("div", { class: "n" }, h("b", { text: s.name }),
        h("small", { text: [s.server, groupLabel(s, groups)].filter(Boolean).join(" · ") }),
        h("small", {}, statusLine(s)),
        g && g.fix_text ? h("small", {}, h("b", { text: t("fixLabel") + " " }), g.fix_text) : null)));
  }
  for (const a of alerts) {
    items.push(h("div", { class: "card alertcard" }, h("span", { class: "aglyph " + (a.crit ? "bad" : "warn") }, icon(a.crit ? "alert" : "warn")),
      h("div", { class: "n" }, h("b", { text: a.server }),
        h("small", { text: t(a.key) + " " + a.pct + "% · " + t(a.crit ? "levelCritical" : "levelWarning") }))));
  }
  return h("section", {},
    h("div", { class: "sechead" }, h("div", {}, h("h2", { text: t("recentAlerts") }), h("p", { class: "muted", text: t("recentAlertsSub") }))),
    items.length ? h("div", { class: "grid agrid" }, items) : h("p", { class: "muted", text: t("attentionNone") }));
}

function overviewBody(st, refresh, rerender) {
  const monitored = st.services.filter((s) => s.monitored);
  const known = monitored.filter((s) => s.ok !== null);
  const down = known.filter((s) => !s.ok);
  const up = known.length - down.length;
  const alerts = metricAlerts(st);
  const crit = down.length + alerts.filter((a) => a.crit).length;
  const warns = alerts.filter((a) => !a.crit).length;
  let cls = "ok", key = "allGood";
  if (!monitored.length && !st.servers.length) { cls = ""; key = "nothingYet"; }
  else if (crit) { cls = "bad"; key = "someIssues"; }
  else if (warns) { cls = "warn"; key = "someIssues"; }
  else if (monitored.length && !known.length) { cls = ""; key = "checking"; }
  const online = st.servers.filter((sv) => serverOnline(st, sv) === "on").length;
  const badServers = st.servers.filter((sv) => serverStats(st, sv).down > 0 || alerts.some((a) => a.server === sv.name)).length;
  const pend = monitored.length - known.length;
  const wrap = h("div", {},
    h("div", { class: "head" }, h("div", {}, h("h2", { text: t("navOverview") }), h("p", { class: "muted", text: t("overviewSub") })),
      h("div", { class: "rowbtns" }, pill(cls, t(key)),
        h("button", { class: "btn secondary", onclick: () => refresh() }, icon("refresh"), t("refresh")))),
    h("div", { class: "grid four" },
      kpi("kpiServersOnline", online, "/" + st.servers.length, null, "", badServers + " " + t("withIssues"), ""),
      kpi("kpiServicesHealthy", up, "/" + monitored.length, null, "", t("monitoredWord"), pend + " " + t("pendingWord")),
      kpi("kpiCritical", crit, "", null, "", t("needsInvestigation"), "", crit ? "crit" : ""),
      kpi("kpiWarnings", warns, "", null, "", t("resourceWarnings"), "", warns ? "warn" : "")),
    serversSection(st, rerender),
    categoriesSection(st, refresh),
    alertsSection(monitored, st.groups, alerts),
    h("div", { class: "grid mb" }, availabilityChart(st.services)),
    h("details", { class: "card" }, h("summary", { text: t("servicesTitle") }),
      servicesTable(monitored, st.groups, refresh)));
  return wrap;
}

// ---- servers ------------------------------------------------------------------

async function pageServers(main) {
  const st = await guard(() => api("GET", "/api/status"));
  if (!st) return;
  main.append(h("div", { class: "head" }, h("h2", { text: t("navServers") })));
  maybeOpenPicker(st);
  if (!st.servers.length) { main.append(emptyState(t("noServers") + " " + t("emptyServersNext"), t("navAddServer"), () => go("addserver"))); return; }
  const rows = st.servers.map((sv) => {
    const x = serverStats(st, sv);
    return h("tr", {}, h("td", {}, h("b", { text: sv.name })), h("td", { text: sv.host || "" }), h("td", { text: String(x.total) }),
      h("td", { text: String(x.up) }), h("td", { text: String(x.down) }),
      h("td", {}, pill(x.cls, t(x.key))),
      h("td", {}, h("div", { class: "rowbtns" },
        h("button", { class: "btn secondary small", text: t("open"), onclick: () => go("server", sv.id) }),
        h("button", { class: "btn secondary small", text: t("chooseServices"), onclick: () => openPicker(sv.id) }))));
  });
  main.append(h("div", { class: "card" }, h("div", { class: "tablewrap" }, h("table", {},
    h("thead", {}, h("tr", {},
      ["colServer", "colHost", "services", "colUp", "colDown", "colStatus", "colActions"].map((k) => h("th", { text: t(k) })))),
    h("tbody", {}, rows)))));
}

async function doRejoin(serverId) {
  const r = await guard(() => api("POST", "/api/servers/" + serverId + "/rejoin"));
  if (!r) return;
  dialog((close) => [h("h3", { text: t("rejoin") }), cmdBox(t("rejoinCommand"), r.command),
    h("menu", {}, h("button", { class: "btn secondary", text: t("close"), onclick: close }))]);
}

async function pageServer(main) {
  const id = current;
  const st = await guard(() => api("GET", "/api/status"));
  if (!st) return;
  const sv = st.servers.find((x) => x.id === id);
  if (!sv) { go("servers"); return; }
  const list = st.services.filter((s) => s.server_id === id && s.monitored);
  const refresh = () => render();
  main.append(h("div", { class: "head" }, h("h2", { text: t("serverTitle") + ": " + sv.name }),
      h("button", { class: "btn", text: t("chooseServices"), onclick: () => openPicker(id) })),
    h("div", { class: "card mb" }, list.length ? servicesTable(list, st.groups, refresh)
      : h("p", { class: "muted", i18n: "noneMonitored" })));

  const output = h("div");
  const ssh = list.filter((s) => s.kind === "systemd" || s.kind === "docker");
  const checks = new Map();
  const allow = h("div", { class: "box" }, h("h3", { text: t("allowRestart") }), h("p", { class: "muted", text: t("allowRestartHelp") }));
  for (const s of ssh) {
    const cb = h("input", { type: "checkbox" });
    cb.checked = s.restart_allowed;
    checks.set(s.id, cb);
    allow.append(h("label", {}, h("span", {}, cb, " " + s.name)));
  }
  if (ssh.length) {
    allow.append(h("button", { class: "btn", text: t("makeAllowCommand"), onclick: async () => {
      const ids = [...checks].filter(([, cb]) => cb.checked).map(([sid]) => sid);
      const r = await guard(() => api("POST", "/api/servers/" + id + "/allow-restart", { service_ids: ids }));
      if (r) output.replaceChildren(cmdBox(t("runCommand"), r.command));
    } }));
    main.append(allow);
  }
  main.append(h("div", { class: "box rowbtns" },
    h("button", { class: "btn secondary", text: t("rejoin"), onclick: () => doRejoin(id) }),
    h("button", { class: "btn secondary", text: t("showUninstall"), onclick: async () => {
      const r = await guard(() => api("GET", "/api/servers/" + id + "/uninstall-command"));
      if (r) output.replaceChildren(cmdBox(t("uninstallCommand"), r.uninstall_command));
    } }),
    h("button", { class: "btn danger", text: t("removeServer"), onclick: () => removeServerFlow(id) })), output);
}

// ---- add server -------------------------------------------------------------------

function pageAddServer(main) {
  const name = h("input", { type: "text", maxlength: "100" });
  const out = h("div");
  const err = h("p", { class: "err" });
  main.append(h("div", { class: "box" }, h("h2", { i18n: "addServerTitle" }), field("serverName", name), err,
    h("button", { class: "btn", i18n: "makeCommand", onclick: async (ev) => {
      err.textContent = "";
      if (!name.value.trim()) return;
      const btn = ev.currentTarget;
      btn.disabled = true;
      try {
        const r = await api("POST", "/api/join-codes", { name: name.value.trim(), purpose: "join" });
        btn.classList.add("hidden");
        name.disabled = true;
        out.replaceChildren(cmdBox(h("span", { i18n: "runCommand" }), r.command), waitForReport(r.server_id));
      } catch (e) {
        btn.disabled = false;
        if (!(e instanceof ApiError)) throw e;
        err.textContent = errText(e, {});
      }
    } })), out);
}

const JOIN_WAIT_MS = 15 * 60 * 1000; // the join code lives 15 minutes

function waitForReport(serverId) {
  const box = h("div", { class: "box" }, h("p", { class: "muted", i18n: "waitingReport" }));
  const started = Date.now();
  const poll = async () => {
    if (view !== "addserver" || !box.isConnected) { stopTimer(); return; }
    if (Date.now() - started > JOIN_WAIT_MS) {
      stopTimer();
      box.replaceChildren(h("p", { class: "err", i18n: "joinExpired" }));
      return;
    }
    let st;
    try { st = await api("GET", "/api/status"); } catch (e) { return; }
    const found = st.services.filter((s) => s.server_id === serverId);
    if (!found.length) return;
    stopTimer();
    box.replaceChildren(h("p", { i18n: "discovered" }),
      h("button", { class: "btn", i18n: "chooseServices", onclick: () => openPicker(serverId) }));
    maybeOpenPicker(st);
  };
  stopTimer();
  timer = setInterval(poll, 3000);
  return box;
}

// ---- service picker popup ---------------------------------------------------------

const pickerSeen = new Set(); // servers whose popup was already shown automatically this session
let pickerOpen = false;

function maybeOpenPicker(st) {
  if (pickerOpen || $("dlg").open) return;
  const sv = st.servers.find((x) => !x.reviewed && !pickerSeen.has(x.id)
    && st.services.some((s) => s.server_id === x.id));
  if (sv) openPicker(sv.id);
}

async function openPicker(serverId) {
  if (pickerOpen) return;
  pickerSeen.add(serverId);
  pickerOpen = true;
  try {
    const st = await guard(() => api("GET", "/api/status"));
    const groups = st && await guard(() => api("GET", "/api/groups"));
    const sv = st && st.servers.find((x) => x.id === serverId);
    if (!sv || !groups) { pickerOpen = false; return; }
    showPicker(sv, st.services.filter((s) => s.server_id === serverId), groups);
  } catch (e) { pickerOpen = false; throw e; }
}

function showPicker(sv, list, groups) {
  const KINDS = [["systemd", "kindHeadSystemd"], ["docker", "kindHeadDocker"], ["tcp", "kindHeadPorts"]];
  const firstGroup = groups[0] ? groups[0].name : "";
  const rows = []; // {s, kind, check, pick, el}
  const sections = [];
  const total = h("span", { class: "muted", "aria-live": "polite" });
  const search = h("input", { type: "search", "aria-label": t("searchServices"), placeholder: t("searchServices") });
  const none = h("p", { class: "muted hidden", i18n: "noMatch" });
  const dlg = $("dlg");
  let done = false;

  const visible = (r) => !r.el.classList.contains("hidden");
  const update = () => {
    for (const r of rows) r.el.classList.toggle("on", r.check.checked);
    for (const sec of sections) {
      const mine = rows.filter((r) => r.kind === sec.kind);
      const on = mine.filter((r) => r.check.checked).length;
      sec.count.textContent = on + "/" + mine.length + " " + t("selected");
      const vis = mine.filter(visible);
      sec.el.classList.toggle("hidden", !vis.length);
      sec.toggle.textContent = vis.length && vis.every((r) => r.check.checked) ? t("selectNone") : t("selectAll");
    }
    total.textContent = rows.filter((r) => r.check.checked).length + " " + t("selected");
    none.classList.toggle("hidden", rows.some(visible));
  };
  search.addEventListener("input", () => {
    const q = search.value.trim().toLowerCase();
    for (const r of rows) r.el.classList.toggle("hidden", !!q && !r.s.name.toLowerCase().includes(q));
    update();
  });

  const body = h("div", { class: "pk-body" });
  for (const [kind, key] of KINDS) {
    const items = list.filter((s) => s.kind === kind);
    if (!items.length) continue;
    const count = h("span", { class: "muted" });
    const toggle = h("button", { class: "btn secondary small" });
    const el = h("section", { class: "pk-sec", "aria-label": t(key) });
    sections.push({ kind, el, count, toggle });
    toggle.addEventListener("click", () => {
      const vis = rows.filter((r) => r.kind === kind && visible(r));
      const all = vis.every((r) => r.check.checked);
      for (const r of vis) r.check.checked = !all;
      update();
    });
    el.append(h("div", { class: "pk-head" }, h("h4", { i18n: key }), count, toggle));
    for (const s of items) {
      const check = h("input", { type: "checkbox", id: "pk-" + s.id });
      check.checked = s.monitored || (!sv.reviewed && !!s.suggested);
      const pick = h("select", { class: "small", "aria-label": t("moveTo") + ": " + s.name });
      for (const g of groups) pick.append(h("option", { value: g.name, text: g.name }));
      pick.value = groups.some((g) => g.name === s.grp) ? s.grp : firstGroup;
      const card = h("div", { class: "pk-row" },
        h("label", { class: "pk-name", for: "pk-" + s.id }, check, h("span", { text: s.name })), pick);
      check.addEventListener("change", update);
      rows.push({ s, kind, check, pick, el: card });
      el.append(card);
    }
    body.append(el);
  }
  body.append(none);

  const finish = async (save) => {
    if (done) return;
    done = true;
    const payload = save
      ? { services: rows.map((r) => ({ id: r.s.id, monitored: r.check.checked, grp: r.pick.value || null })) } : {};
    const r = await guard(() => api("POST", "/api/servers/" + sv.id + "/review", payload));
    if (save && !r) { done = false; return; } // save failed: keep the popup open to retry
    if (save) toast(t("saved"));
    if (dlg.open) dlg.close();
    render();
  };

  dialog(() => {
    dlg.className = "wide";
    dlg.setAttribute("aria-labelledby", "pk-title");
    return [
      h("h3", { id: "pk-title", text: t("pickerTitle") + ": " + sv.name }),
      h("p", { class: "muted", i18n: "pickerHelp" }),
      search, body,
      h("div", { class: "pk-foot" }, total,
        h("menu", {},
          h("button", { class: "btn secondary", i18n: "cancel", onclick: () => finish(false) }),
          h("button", { class: "btn", i18n: "save", onclick: () => finish(true) }))),
    ];
  });
  // Esc or backdrop close: treat as dismissed so the popup does not nag again
  dlg.addEventListener("close", () => {
    pickerOpen = false;
    if (!done) { done = true; api("POST", "/api/servers/" + sv.id + "/review", {}).then(() => render(), () => {}); }
  }, { once: true });
  update();
  search.focus();
}

// ---- add check -----------------------------------------------------------------------

async function pageAddCheck(main) {
  const groups = await guard(() => api("GET", "/api/groups"));
  if (!groups) return;
  const name = h("input", { type: "text", maxlength: "100" });
  const grp = h("select", {}, groups.map((g) => h("option", { value: g.name, text: g.name })));
  const kind = h("select", {}, h("option", { value: "tcp", text: t("kindTcp") }), h("option", { value: "http", text: t("kindHttp") }));
  const host = h("input", { type: "text", maxlength: "253" });
  const port = h("input", { type: "number", min: "1", max: "65535" });
  const url = h("input", { type: "text", maxlength: "2000" });
  const contains = h("input", { type: "text", maxlength: "200" });
  const tcp = h("div", {}, field("host", host), field("port", port));
  const web = h("div", { class: "hidden" }, field("url", url), field("contains", contains));
  const err = h("p", { class: "err" });
  kind.addEventListener("change", () => {
    tcp.classList.toggle("hidden", kind.value !== "tcp");
    web.classList.toggle("hidden", kind.value !== "http");
  });
  main.append(h("div", { class: "box" }, h("h2", { text: t("addCheckTitle") }),
    field("checkName", name), field("group", grp), field("kind", kind), tcp, web, err,
    h("button", { class: "btn", text: t("addCheck"), onclick: async () => {
      err.textContent = "";
      const body = { name: name.value, grp: grp.value, kind: kind.value };
      if (kind.value === "tcp") { body.host = host.value; body.port = port.value ? Number(port.value) : null; }
      else { body.url = url.value; body.contains = contains.value || null; }
      try { await api("POST", "/api/services", body); toast(t("saved")); go("overview"); } catch (e) {
        if (!(e instanceof ApiError)) throw e;
        err.textContent = errText(e, {});
      }
    } })));
}

// ---- groups --------------------------------------------------------------------------

async function pageGroups(main) {
  const groups = await guard(() => api("GET", "/api/groups"));
  if (!groups) return;
  const rows = groups.map((g) => ({ id: g.id, name: g.name, ok_text: g.ok_text, warn_text: g.warn_text,
    bad_text: g.bad_text, fix_text: g.fix_text }));
  const holder = h("div");
  const draw = () => {
    holder.replaceChildren();
    rows.forEach((g, i) => {
      const inputs = {};
      const box = h("div", { class: "box" });
      for (const [col, key] of [["name", "groupName"], ["ok_text", "okText"], ["warn_text", "warnText"],
        ["bad_text", "badText"], ["fix_text", "fixText"]]) {
        inputs[col] = h("input", { type: "text", maxlength: col === "name" ? "100" : "300" });
        inputs[col].value = g[col] || "";
        inputs[col].addEventListener("input", () => { g[col] = inputs[col].value; });
        box.append(field(key, inputs[col]));
      }
      box.append(
        h("button", { class: "btn secondary small", text: t("moveUp"), disabled: i === 0,
          onclick: () => { rows.splice(i - 1, 0, rows.splice(i, 1)[0]); draw(); } }), " ",
        h("button", { class: "btn secondary small", text: t("moveDown"), disabled: i === rows.length - 1,
          onclick: () => { rows.splice(i + 1, 0, rows.splice(i, 1)[0]); draw(); } }));
      holder.append(box);
    });
  };
  draw();
  main.append(h("h2", { text: t("groupsTitle") }), holder,
    h("button", { class: "btn", text: t("save"), onclick: () => guard(async () => {
      await api("PUT", "/api/groups", rows); toast(t("saved"));
    }, { 409: "errGeneric", 422: "errGeneric" }) }));
}

// ---- audit ---------------------------------------------------------------------------

async function pageAudit(main) {
  const rows = await guard(() => api("GET", "/api/audit?limit=100"));
  if (!rows) return;
  main.append(h("h2", { text: t("auditTitle") }));
  if (!rows.length) { main.append(h("p", { class: "muted", text: t("noAudit") })); return; }
  const tbl = h("table", {}, h("thead", {}, h("tr", {},
    ["colTime", "colActor", "colAction", "colTarget", "colOutcome"].map((k) => h("th", { text: t(k) })))),
    h("tbody", {}, rows.map((r) => h("tr", {}, h("td", { text: fmtTime(r.ts) }), h("td", { text: r.actor }),
      h("td", { text: r.action }), h("td", { text: r.target }), h("td", { text: r.outcome })))));
  main.append(h("div", { class: "box" }, tbl));
}

// ---- detail drawer ---------------------------------------------------------------------
// A modal side sheet (inline-end, full screen on phones) for one server or one service.
// The URL hash (#server/ID, #service/ID) is the single source of truth, so Back closes it
// and a link opens it directly. Data comes from the existing /api/status payload.

const DRAWER_RE = /^#(server|service)\/(\d+)$/;
let drawerKind = null, drawerId = null, drawerOpener = null, drawerOpenKey = "";
let drawerSt = null, drawerTimer = null, drawerSeq = 0, drawerClosing = false, drawerHiding = false;

function hashTarget() {
  const m = DRAWER_RE.exec(location.hash);
  return m ? { kind: m[1], id: Number(m[2]) } : null;
}

function drawerDepth() { return (history.state && history.state.drawerDepth) || 0; }

function openDrawer(kind, id, opener) {
  if (!$("drawer").open) { drawerOpener = opener || document.activeElement; drawerOpenKey = kind + ":" + id; }
  const target = "#" + kind + "/" + id;
  if (location.hash !== target) history.pushState({ drawerDepth: drawerDepth() + 1 }, "", target);
  syncDrawer();
}

function closeDrawer() {
  const n = drawerDepth();
  if (n > 0) { drawerClosing = true; history.go(-n); return; } // popstate then closes it
  if (hashTarget()) history.replaceState(null, "", location.pathname + location.search);
  syncDrawer();
}

function hideDrawer() {
  const dlg = $("drawer");
  clearInterval(drawerTimer);
  drawerTimer = null;
  drawerSeq++;
  drawerKind = null;
  drawerId = null;
  if (!dlg.open || drawerHiding) return;
  drawerHiding = true;
  const opener = drawerOpener, key = drawerOpenKey;
  drawerOpener = null;
  drawerOpenKey = "";
  dlg.classList.remove("in");
  const reduced = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  setTimeout(() => {
    drawerHiding = false;
    if (drawerKind) return; // reopened meanwhile
    if (dlg.open) dlg.close();
    const back = (opener && opener.isConnected && opener) || (key && document.querySelector('[data-open="' + key + '"]')) || $("main");
    back.focus();
  }, reduced ? 0 : 200);
}

async function syncDrawer() {
  if (drawerClosing) {
    drawerClosing = false;
    if (hashTarget()) history.replaceState(null, "", location.pathname + location.search); // deep-link entry
  }
  const tg = authed ? hashTarget() : null;
  const dlg = $("drawer");
  if (!tg) { hideDrawer(); return; }
  if (dlg.open && drawerKind === tg.kind && drawerId === tg.id) return;
  const wasOpen = dlg.open;
  const seq = ++drawerSeq;
  drawerKind = tg.kind;
  drawerId = tg.id;
  if (!wasOpen) {
    drawerOpenKey = drawerOpenKey || tg.kind + ":" + tg.id;
    $("drawerTitle").textContent = t("loading");
    $("drawerSub").replaceChildren();
    $("drawerBody").replaceChildren(h("div", { class: "skel skelcard", "aria-hidden": "true" }));
    dlg.showModal();
  }
  requestAnimationFrame(() => dlg.classList.add("in"));
  clearInterval(drawerTimer);
  drawerTimer = setInterval(() => loadDrawer(drawerSeq), 15000);
  await loadDrawer(seq);
}

async function loadDrawer(seq) {
  const st = await guard(() => api("GET", "/api/status"));
  if (seq !== drawerSeq || !drawerKind) return;
  if (!st) { $("drawerBody").replaceChildren(h("p", { class: "err", text: t("errNetwork") })); return; }
  paintDrawer(st);
}

function paintDrawer(st) {
  drawerSt = st;
  const body = $("drawerBody");
  const btns = [...body.querySelectorAll("button")];
  const idx = body.contains(document.activeElement) ? btns.indexOf(document.activeElement) : -1;
  const top = body.scrollTop;
  const out = (drawerKind === "server" ? serverDrawer : serviceDrawer)(st);
  if (!out) {
    $("drawerTitle").textContent = t("drawerNotFound");
    $("drawerSub").replaceChildren();
    body.replaceChildren(h("button", { class: "btn secondary", text: t("close"), onclick: closeDrawer }));
    return;
  }
  $("drawerTitle").textContent = out.title;
  $("drawerSub").replaceChildren(...out.sub);
  body.replaceChildren(...out.nodes.filter(Boolean));
  body.scrollTop = top;
  if (idx >= 0) ([...body.querySelectorAll("button")][idx] || $("drawerClose")).focus();
}

function dsec(titleKey, ...kids) { return h("section", { class: "dsec" }, h("h3", { text: t(titleKey) }), ...kids.flat(Infinity)); }

function facts(rows) {
  const dl = h("dl", { class: "facts" });
  for (const [k, v] of rows) dl.append(h("dt", { text: t(k) }), h("dd", {}, v));
  return dl;
}

function historyBlock(list) {
  if (!list.length) return h("p", { class: "muted", text: t("noData") });
  const up = list.filter((r) => r.ok).length;
  return h("div", {}, historyStrip(list),
    h("div", { class: "foot" }, h("span", { text: t("availabilityPct") }),
      h("span", { text: (Math.round(up * 1000 / list.length) / 10) + "% · " + t("checksCount").replace("{n}", list.length) })));
}

function serverDrawer(st) {
  const sv = st.servers.find((x) => x.id === drawerId);
  if (!sv) return null;
  const th = st.thresholds || { warn: 75, crit: 90 };
  const mon = st.services.filter((s) => s.server_id === sv.id && s.monitored);
  const on = serverOnline(st, sv);
  const memPct = sv.mem_total ? sv.mem_used * 100 / sv.mem_total : null;
  const diskPct = sv.disk_total ? sv.disk_used * 100 / sv.disk_total : null;
  const refresh = () => loadDrawer(drawerSeq);
  const statePillNode = on === "on" ? pill("ok", t("svOnline"), "check") : on === "off" ? pill("bad", t("svOffline"), "x")
    : pill("", t("stPending"), "clock");
  return {
    title: sv.name,
    sub: [statePillNode],
    nodes: [
      dsec("drawerResources",
        facts([["colHost", sv.host || "—"], ["kind", t(TYPE_KEY[sv.type] || "type_linux")],
          ["vcpu", sv.ncpu ? String(sv.ncpu) : "—"], ["lastCheck", agoEl(serverLastCheck(st, sv), "")]]),
        metricRow("alertCpu", sv.cpu_pct, sv.ncpu ? sv.ncpu + " " + t("vcpu") : "", th),
        metricRow("alertRam", memPct, sv.mem_total ? fmtBytes(sv.mem_used) + " / " + fmtBytes(sv.mem_total) : "", th),
        metricRow("alertDisk", diskPct, sv.disk_total ? fmtBytes(sv.disk_used) + " / " + fmtBytes(sv.disk_total) : "", th)),
      dsec("history24", historyBlock(mon.flatMap((s) => s.history || []))),
      dsec("drawerServices", mon.length ? mon.map((s) => catRow(s, refresh))
        : emptyState(t("noneMonitored"), t("chooseServices"), () => openPicker(sv.id))),
      dsec("drawerActions", h("div", { class: "rowbtns" },
        h("button", { class: "btn", text: t("chooseServices"), onclick: () => openPicker(sv.id) }),
        h("button", { class: "btn secondary", text: t("details"), onclick: () => { closeDrawer(); go("server", sv.id); } }),
        h("button", { class: "btn secondary", text: t("rejoin"), onclick: () => doRejoin(sv.id) }),
        h("button", { class: "btn danger", text: t("removeServer"), onclick: () => removeServerFlow(sv.id) }))),
    ],
  };
}

function serviceDrawer(st) {
  const s = st.services.find((x) => x.id === drawerId);
  if (!s) return null;
  const stt = serviceState(s);
  const g = st.groups.find((x) => x.name === s.grp);
  const refresh = () => loadDrawer(drawerSeq);
  const serverNode = s.server_id
    ? h("button", { class: "linkbtn", text: s.server, onclick: (ev) => openDrawer("server", s.server_id, ev.currentTarget) })
    : "—";
  const acts = h("div", { class: "rowbtns" });
  if (s.detail === "identity_changed" && s.server_id) {
    acts.append(h("button", { class: "btn", text: t("rejoin"), onclick: () => doRejoin(s.server_id) }));
  }
  if ((s.kind === "systemd" || s.kind === "docker") && s.restart_allowed && s.monitored) acts.append(restartButton(s, refresh));
  return {
    title: s.name,
    sub: [statePill(stt)],
    nodes: [
      dsec("colStatus", stt === "ok" || stt === "bad" ? h("p", {}, statusLine(s)) : h("p", { class: "muted", text: t(stt === "off" ? "notMonitored" : "pending") }),
        stt === "bad" && g && g.fix_text ? h("p", { class: "fix" }, h("b", { text: t("fixLabel") + " " }), g.fix_text) : null),
      dsec("services", facts([["colServer", serverNode], ["kind", s.kind || "—"], ["port", s.port ? String(s.port) : "—"],
        ["colGroup", groupLabel(s, st.groups)], ["lastCheck", agoEl(s.ts, "")]])),
      s.kind === "docker" ? dockerSection(s) : null,
      dsec("history24", s.monitored ? historyBlock(s.history || []) : h("p", { class: "muted", text: t("notMonitored") })),
      acts.children.length ? dsec("drawerActions", acts) : null,
    ],
  };
}

function removeServerFlow(id) {
  confirmDialog(t("removeTitle"), t("removeBody"), async () => {
    const r = await guard(() => api("DELETE", "/api/servers/" + id));
    if (!r) return;
    toast(t("removed"));
    if (drawerKind) closeDrawer();
    go("servers");
    dialog((close) => [h("h3", { i18n: "removed" }),
      h("p", { class: "bad-text", i18n: "copyNow" }),
      cmdBox(t("uninstallCommand"), r.uninstall_command),
      h("menu", {}, h("button", { class: "btn secondary", i18n: "close", onclick: close }))]);
  }, true);
}

$("drawerClose").append(icon("x"));
$("drawerClose").addEventListener("click", closeDrawer);
$("drawer").addEventListener("cancel", (ev) => { ev.preventDefault(); closeDrawer(); }); // Esc
$("drawer").addEventListener("click", (ev) => { if (ev.target === $("drawer")) closeDrawer(); }); // backdrop
window.addEventListener("popstate", syncDrawer);
window.addEventListener("hashchange", syncDrawer);
setInterval(tickAgo, 5000);

// ---- start ---------------------------------------------------------------------------

$("langBtn").addEventListener("click", () => setLang(lang === "ar" ? "en" : "ar"));
$("logoutBtn").addEventListener("click", async () => {
  stopTimer();
  try { await api("POST", "/api/logout"); } catch (e) { /* ignore */ }
  authed = false;
  await boot();
});
boot();
