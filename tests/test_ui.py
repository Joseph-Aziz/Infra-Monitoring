import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from churchmon import app as appmod, auth, checks

UI = Path(appmod.__file__).parent / "ui"
BANNED = ["uae" + "coptics", "shab" + "abdb", "192." + "168.", "st" + "antony", "Whats" + "App"]


@pytest.fixture
def app(tmp_path, monkeypatch):
    auth.reset_rate_limits()
    monkeypatch.setattr(checks, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(appmod.bootstrap, "ensure_tls", lambda d: "ab" * 32)
    monkeypatch.setattr(appmod.bootstrap, "ensure_ssh_key", lambda d: "ssh-ed25519 AAAA x")
    return appmod.create_app(tmp_path, poll=False)


@pytest.mark.parametrize("scheme", ["https", "http"])
def test_ui_served_and_no_church_strings(app, scheme):
    c = TestClient(app, base_url=f"{scheme}://testserver")
    r = c.get("/")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    assert "<html" in r.text
    for path in ("/static/i18n.js", "/static/app.js"):
        assert c.get(path).status_code == 200
    for f in UI.iterdir():
        text = f.read_text(encoding="utf-8")
        for bad in BANNED:
            assert bad.lower() not in text.lower(), (f.name, bad)


def test_static_traversal_blocked(app):
    c = TestClient(app, base_url="https://testserver")
    for p in ("/static/../app.py", "/static/%2e%2e/app.py", "/static/..%2fapp.py"):
        assert c.get(p).status_code in (400, 404)


def test_http_listener_allowlist_with_ui(app):
    c = TestClient(app, base_url="http://testserver")
    assert c.get("/static/app.js").status_code == 200
    assert c.head("/").status_code == 200
    assert c.post("/static/app.js").status_code == 404
    assert c.get("/api/csrf").json()["setup_needed"] is True
    assert c.get("/api/status").status_code == 404
    assert c.get("/api/audit").status_code == 404
    assert c.get("/api/groups").status_code == 404


def _dict_keys(name):
    src = (UI / "i18n.js").read_text(encoding="utf-8")
    m = re.search(rf"\b{name}\s*:\s*\{{(.*?)\n  \}}", src, re.S)
    assert m, name
    return set(re.findall(r"^\s*([A-Za-z0-9_]+)\s*:", m.group(1), re.M))


def test_i18n_keys_match():
    ar, en = _dict_keys("ar"), _dict_keys("en")
    assert en and ar == en, (ar ^ en)


def test_every_used_key_exists():
    en = _dict_keys("en")
    used = set(re.findall(r"""\bt\(\s*['"]([A-Za-z0-9_]+)['"]""", (UI / "app.js").read_text(encoding="utf-8")))
    used |= set(re.findall(r"""i18n:\s*['"]([A-Za-z0-9_]+)['"]""", (UI / "app.js").read_text(encoding="utf-8")))
    used |= set(re.findall(r'data-i18n="([A-Za-z0-9_]+)"', (UI / "index.html").read_text(encoding="utf-8")))
    assert used - en == set()


def test_no_innerhtml_and_buttons_typed():
    js = (UI / "app.js").read_text(encoding="utf-8")
    assert "innerHTML" not in js and "insertAdjacentHTML" not in js
    html = (UI / "index.html").read_text(encoding="utf-8")
    for tag in re.findall(r"<button\b[^>]*>", html):
        assert 'type="button"' in tag, tag
    assert "innerHTML" not in html


def test_ui_has_history_and_setup_flag():
    js = (UI / "app.js").read_text(encoding="utf-8")
    assert "setup_needed" in js and "s.history" in js and "/api/setup" not in js.split("function pageSetup")[0]
    assert re.search(r"function render\(\) \{\s*stopTimer\(\);", js)  # render() stops the refresh first


def test_boot_short_circuits_on_http_before_api_call():
    js = (UI / "app.js").read_text(encoding="utf-8")
    body = js.split("async function boot()")[1].split("function renderAuth")[0]
    guard = body.index('location.protocol === "http:"')
    assert guard < body.index('api("GET", "/api/status")')
    assert "httpNotice()" in body[guard:body.index('api("GET"')] and "return" in body[guard:body.index('api("GET"')]


def test_overview_has_not_sorted_card_and_dashboard_lists_monitored_only():
    js = (UI / "app.js").read_text(encoding="utf-8")
    body = js.split("function overviewBody")[1].split("// ---- servers")[0]
    cats = js.split("function categoriesSection")[1].split("function alertsSection")[0]
    assert 't("notSorted")' in cats and "st.groups.some" in cats and "servicesTable(monitored, st.groups, refresh)" in body
    assert "const members = st.services.filter((s) => s.grp === g.name && s.monitored)" in cats
    assert "serviceRow(s, groups, refresh)" in js.split("function servicesTable")[1].split("function bar")[0]
    assert '"colHost"' in js.split("async function pageServers")[1].split("async function doRejoin")[0]
    en = _dict_keys("en")
    assert {"colHost", "notSorted", "kindHeadSystemd", "kindHeadDocker", "kindHeadPorts"} <= en


def test_service_picker_popup():
    js = (UI / "app.js").read_text(encoding="utf-8")
    html = (UI / "index.html").read_text(encoding="utf-8")
    # join flow ends in the popup; no inline per-service picker any more
    wait = js.split("function waitForReport")[1].split("// ---- service picker")[0]
    assert "maybeOpenPicker(st)" in wait and 'type: "checkbox"' not in wait and "watchAll" not in js
    pk = js.split("function showPicker")[1].split("// ---- add check")[0]
    assert "s.suggested" in pk and "sv.reviewed" in pk and "/review" in pk
    assert 'type: "search"' in pk and "aria-labelledby" in pk and 'selectAll' in pk
    assert "kindHeadSystemd" in pk and "kindHeadDocker" in pk and "kindHeadPorts" in pk
    # server pages: single button, only monitored services listed
    server = js.split("async function pageServer(")[1].split("// ---- add server")[0]
    assert "openPicker(id)" in server and "s.server_id === id && s.monitored" in server
    assert "openPicker(sv.id)" in js.split("async function pageServers")[1].split("async function doRejoin")[0]
    assert "dialog.wide" in html and "padding-inline-end" in html
    en = _dict_keys("en")
    assert {"chooseServices", "pickerTitle", "pickerHelp", "searchServices", "selected", "selectAll",
            "selectNone", "noMatch", "noneMonitored"} <= en


def test_dashboard_servers_categories_alerts():
    js = (UI / "app.js").read_text(encoding="utf-8")
    cats = js.split("function categoriesSection")[1].split("function alertsSection")[0]
    # every monitored service is listed by name with its own status pill, not just a count
    row = js.split("function catRow")[1].split("function categoriesSection")[0]
    assert "s.name" in row and "statePill(" in row and "s.server" in row and "s.port" in row
    assert "members.map((s) => catRow(s, refresh))" in cats and "restartButton(s, refresh)" in row
    srv = js.split("function serverCard")[1].split("const GROUP_SUB")[0]
    for k in ("alertCpu", "alertRam", "alertDisk", "lastCheck", "chooseServices", "details"):
        assert f'"{k}"' in srv, k
    assert chr(0x2014) in js  # missing metrics show an em dash
    assert "types.length > 1" in js and 'st.servers.some((sv) => sv.type === k)' in js  # empty tabs hidden
    en = _dict_keys("en")
    for g in ("Proxy", "App servers"):
        assert g in js.split("const GROUP_SUB")[1].split("};")[0]
    assert {"subProxy", "subApp", "subDatabase", "subContainers", "tab_all", "tab_linux", "tab_database",
            "tab_docker", "type_linux", "type_database", "type_docker", "kpiServersOnline", "kpiServicesHealthy",
            "kpiCritical", "kpiWarnings", "recentAlerts", "servicesByCategory", "agoSec", "svOnline"} <= en


def test_light_theme_and_dashboard_structure():
    html = (UI / "index.html").read_text(encoding="utf-8")
    js = (UI / "app.js").read_text(encoding="utf-8")
    assert "--bg:#f4f7fb" in html and "prefers-color-scheme" not in html
    assert "https://" not in html and "@import" not in html and "http-equiv" not in html
    assert 'id="nav" class="tabs"' in html and "position:sticky" in html and "@media(max-width:600px)" in html
    for fn in ("function kpi(", "function availability(", "function serverCard(", "function categoriesSection(",
               "function alertsSection(", "function servicesTable("):
        assert fn in js
    assert "function metricAlerts(" in js and "st.thresholds" in js
    # logical properties only (RTL)
    assert not re.search(r"(margin|padding|border)-(left|right)|text-align:\s*(left|right)", html.replace("direction:ltr;text-align:left", ""))
