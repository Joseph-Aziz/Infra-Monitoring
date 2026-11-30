"use strict";
// Church Monitor page. All server data is written with textContent (never as markup).

let lang = "en";
try { lang = localStorage.getItem("cm_lang") || (navigator.language || "en").slice(0, 2); } catch (e) { /* storage blocked */ }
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
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat()) {
    if (kid === null || kid === undefined || kid === false) continue;
    el.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
  }
  return el;
}

function applyLang() {
  document.documentElement.lang = lang;
  document.documentElement.dir = lang === "ar" ? "rtl" : "ltr";
  document.title = t("appName");
  document.querySelectorAll("[data-i18n]").forEach((el) => { el.textContent = t(el.dataset.i18n); });
  $("langBtn").textContent = t("langSwitch");
}

function setLang(l) {
  lang = l;
  try { localStorage.setItem("cm_lang", l); } catch (e) { /* ignore */ }
  applyLang();
  if (authed) render(); else boot();
}

// ---- API ----------------------------------------------------------------

class ApiError extends Error {
  constructor(status, detail) { super(detail); this.status = status; this.detail = detail; }
}

async function getCsrf() {
  const r = await fetch("/api/csrf", { credentials: "same-origin" });
  csrf = (await r.json()).csrf;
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
    h("p", { text: label }),
    h("div", { class: "cmd" },
      h("code", { text: command }),
      h("button", { class: "btn", text: t("copy"), onclick: () => copyText(command) })));
}

function field(labelKey, input) { return h("label", {}, t(labelKey), input); }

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
    nav.append(h("button", { class: "btn secondary small" + (view === id ? " on" : ""), text: t(key),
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

async function boot() {
  applyLang();
  const main = $("main");
  await getCsrf().catch(() => {});
  try {
    await api("GET", "/api/status");
    authed = true;
    return go("overview");
  } catch (e) {
    if (!(e instanceof ApiError) || e.status !== 401) {
      main.replaceChildren(h("p", { class: "err", text: e.detail || String(e) }));
      return undefined;
    }
  }
  authed = false;
  renderNav(false);
  // Probe: with no admin, an empty setup request is a 422; once set up it is a 409.
  let needSetup = false;
  try { await api("POST", "/api/setup", { church_name: "", password: "" }); } catch (e) {
    needSetup = e instanceof ApiError && e.status === 422;
  }
  return needSetup ? pageSetup(main) : pageLogin(main);
}

function httpNotice() {
  if (location.protocol !== "http:") return null;
  const url = "https://" + location.hostname + ":8443/";
  return h("p", { class: "muted" }, t("httpNotice") + " ", h("a", { href: url, text: url }));
}

function pageSetup(main) {
  const name = h("input", { type: "text", maxlength: "100", autocomplete: "organization" });
  const pw = h("input", { type: "password", autocomplete: "new-password" });
  const sel = h("select", {}, h("option", { value: "en", text: "English" }), h("option", { value: "ar", text: "العربية" }));
  sel.value = lang;
  const err = h("p", { class: "err" });
  main.replaceChildren(h("div", { class: "box" },
    h("h2", { text: t("setupTitle") }), h("p", { text: t("setupIntro") }), httpNotice(),
    field("churchName", name), field("password", pw), h("p", { class: "muted", text: t("passwordHint") }),
    field("language", sel), err,
    h("button", { class: "btn", text: t("createAdmin"), onclick: async () => {
      err.textContent = "";
      try {
        await api("POST", "/api/setup", { church_name: name.value, password: pw.value, lang: sel.value });
        setLang(sel.value);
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
    h("h2", { text: t("loginTitle") }), httpNotice(), field("password", pw), err,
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
  if (s.detail === "identity_changed") return h("span", { class: "bad", text: t("identityChanged") });
  return h("span", { class: "bad", text: t("downSince") + " " + fmtTime(s.since) + (s.detail ? " (" + s.detail + ")" : "") });
}

function serviceRow(s, groups, refresh) {
  const st = serviceState(s);
  const btns = h("div", { class: "rowbtns" });
  if (s.detail === "identity_changed" && s.server_id) {
    btns.append(h("button", { class: "btn small", text: t("rejoin"), onclick: () => doRejoin(s.server_id) }));
  }
  if ((s.kind === "systemd" || s.kind === "docker") && s.restart_allowed && s.monitored) {
    btns.append(h("button", { class: "btn secondary small", text: t("restart"), onclick: () => confirmDialog(
      t("restartTitle"), t("restartBody") + " " + s.name,
      () => guard(async () => { await api("POST", "/api/restart/" + s.id); toast(t("restartDone")); refresh(); },
        { 403: "errRestart403", 404: "errRestart404", 502: "errRestart502" })) }));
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
  return h("div", { class: "srow" },
    h("span", { class: "dot " + st }),
    h("div", { class: "n" }, h("b", { text: s.name }),
      h("small", {}, s.server ? s.server + " - " : "", statusLine(s)), btns));
}

async function pageOverview(main) {
  const holder = h("div");
  main.append(holder, h("p", { class: "muted", text: t("autoRefresh") }));
  const refresh = async () => {
    if (view !== "overview") return;
    let st;
    try { st = await api("GET", "/api/status"); } catch (e) {
      if (e instanceof ApiError && e.status === 401) { stopTimer(); authed = false; await boot(); }
      return;
    }
    holder.replaceChildren(overviewBody(st, refresh));
  };
  await refresh();
  timer = setInterval(refresh, 15000);
}

function overviewBody(st, refresh) {
  const monitored = st.services.filter((s) => s.monitored);
  const known = monitored.filter((s) => s.ok !== null);
  const down = known.filter((s) => !s.ok);
  let cls = "ok", key = "allGood";
  if (!monitored.length) { cls = "unk"; key = "nothingYet"; }
  else if (!known.length) { cls = "unk"; key = "checking"; }
  else if (down.length === known.length) { cls = "bad"; key = "allDown"; }
  else if (down.length) { cls = "warn"; key = "someIssues"; }
  const wrap = h("div", {}, h("div", { class: "banner " + cls, text: t(key) }));
  const grid = h("div", { class: "groups" });
  for (const g of st.groups) {
    const members = st.services.filter((s) => s.grp === g.name);
    const body = { ok: g.ok_text, warn: g.warn_text, bad: g.bad_text }[g.state];
    const card = h("div", { class: "gcard " + g.state },
      h("div", { class: "gtop" }, h("h3", { text: g.name }),
        h("span", { class: "tag " + g.state, text: t(GROUP_TAG[g.state] || "stEmpty") })));
    if (g.state === "pending") card.append(h("p", { class: "muted", text: t("pendingText") }));
    else if (g.state === "empty") card.append(h("p", { class: "muted", text: t("emptyGroup") }));
    else if (body) card.append(h("p", { text: body }));
    if ((g.state === "bad" || g.state === "warn") && g.fix_text) {
      card.append(h("p", { class: "fix" }, h("b", { text: t("fixLabel") + " " }), g.fix_text));
    }
    for (const s of members) card.append(serviceRow(s, st.groups, refresh));
    grid.append(card);
  }
  wrap.append(grid);
  return wrap;
}

// ---- servers ------------------------------------------------------------------

async function pageServers(main) {
  const st = await guard(() => api("GET", "/api/status"));
  if (!st) return;
  const byServer = new Map();
  for (const s of st.services) {
    if (s.server_id) {
      if (!byServer.has(s.server_id)) byServer.set(s.server_id, { id: s.server_id, name: s.server, list: [] });
      byServer.get(s.server_id).list.push(s);
    }
  }
  if (!byServer.size) { main.append(h("p", { class: "muted", text: t("noServers") })); return; }
  for (const sv of byServer.values()) {
    main.append(h("div", { class: "box" },
      h("div", { class: "gtop" }, h("h3", { text: sv.name }),
        h("button", { class: "btn secondary small", text: t("serverTitle"), onclick: () => go("server", sv.id) })),
      h("p", { class: "muted", text: sv.list.length + " " + t("services") })));
  }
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
  const list = st.services.filter((s) => s.server_id === id);
  if (!list.length) { go("servers"); return; }
  const refresh = () => render();
  const box = h("div", { class: "box" }, h("h2", { text: t("serverTitle") + ": " + list[0].server }));
  for (const s of list) box.append(serviceRow(s, st.groups, refresh));
  main.append(box);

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
  main.append(h("div", { class: "box" },
    h("button", { class: "btn secondary", text: t("rejoin"), onclick: () => doRejoin(id) }), " ",
    h("button", { class: "btn secondary", text: t("showUninstall"), onclick: async () => {
      const r = await guard(() => api("GET", "/api/servers/" + id + "/uninstall-command"));
      if (r) output.replaceChildren(cmdBox(t("uninstallCommand"), r.uninstall_command));
    } }), " ",
    h("button", { class: "btn danger", text: t("removeServer"), onclick: () => confirmDialog(
      t("removeTitle"), t("removeBody"), async () => {
        const r = await guard(() => api("DELETE", "/api/servers/" + id));
        if (!r) return;
        toast(t("removed"));
        view = "servers";
        render();
        $("main").prepend(cmdBox(t("uninstallCommand"), r.uninstall_command));
      }, true) })), output);
}

// ---- add server -------------------------------------------------------------------

function pageAddServer(main) {
  const name = h("input", { type: "text", maxlength: "100" });
  const out = h("div");
  const err = h("p", { class: "err" });
  main.append(h("div", { class: "box" }, h("h2", { text: t("addServerTitle") }), field("serverName", name), err,
    h("button", { class: "btn", text: t("makeCommand"), onclick: async (ev) => {
      err.textContent = "";
      if (!name.value.trim()) return;
      const btn = ev.currentTarget;
      btn.disabled = true;
      try {
        const r = await api("POST", "/api/join-codes", { name: name.value.trim(), purpose: "join" });
        btn.classList.add("hidden");
        name.disabled = true;
        out.replaceChildren(cmdBox(t("runCommand"), r.command), waitForReport(r.server_id));
      } catch (e) {
        btn.disabled = false;
        if (!(e instanceof ApiError)) throw e;
        err.textContent = errText(e, {});
      }
    } })), out);
}

function waitForReport(serverId) {
  const box = h("div", { class: "box" }, h("p", { class: "muted", text: t("waitingReport") }));
  const poll = async () => {
    if (view !== "addserver" || !box.isConnected) { stopTimer(); return; }
    let st;
    try { st = await api("GET", "/api/status"); } catch (e) { return; }
    const found = st.services.filter((s) => s.server_id === serverId);
    if (!found.length) return;
    stopTimer();
    box.replaceChildren(h("p", { text: t("discovered") }));
    for (const s of found) {
      const cb = h("input", { type: "checkbox" });
      cb.checked = s.monitored;
      cb.addEventListener("change", () => guard(async () => {
        await api("PATCH", "/api/services/" + s.id, { monitored: cb.checked }); toast(t("saved"));
      }));
      box.append(h("label", {}, h("span", {}, cb, " " + s.name + " (" + s.kind + ")")));
    }
    box.append(h("button", { class: "btn", text: t("finish"), onclick: () => go("overview") }));
  };
  stopTimer();
  timer = setInterval(poll, 3000);
  return box;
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

// ---- start ---------------------------------------------------------------------------

$("langBtn").addEventListener("click", () => setLang(lang === "ar" ? "en" : "ar"));
$("logoutBtn").addEventListener("click", async () => {
  stopTimer();
  try { await api("POST", "/api/logout"); } catch (e) { /* ignore */ }
  authed = false;
  await boot();
});
boot();
