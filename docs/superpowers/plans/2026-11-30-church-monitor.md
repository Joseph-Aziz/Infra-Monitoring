# Church Monitor Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Open-source, single-container monitoring dashboard that one church admin installs with one command and grows by pasting one join command per server.

**Architecture:** FastAPI app with SQLite state in `/data`, a background poller running http/tcp/ssh checks, and a plain HTML/JS page. Servers are reached over SSH as user `churchmon`, whose key is forced to the `churchmon-ctl` wrapper; the wrapper's units file on each host is the authority for what may be restarted.

**Tech Stack:** Python 3.12, FastAPI 0.115, uvicorn, httpx, `cryptography` (self-signed cert), `argon2-cffi` (password hash), SQLite (stdlib `sqlite3`), bash for host scripts, pytest, Docker.

**Spec:** `docs/superpowers/specs/2026-11-29-church-monitor-design.md`

**Reuse source:** `E:\linkedin\system-handover\agent` (`checks.py`, `ui/index.html`, `host/ikoc-ctl`, `host/setup-host.sh`, `Dockerfile`). Copy and adapt; never import from it. Strip all church-specific text, IPs and names.

## Global Constraints

- One container, all state under `/data` (SQLite `/data/churchmon.db`, SSH key `/data/ssh/`, TLS `/data/tls/`).
- No secrets, IPs or church names in the repository.
- Dashboard never stores server passwords; never sends a remote command other than `status <name>`, `restart <name>`, `list`.
- Host user is `churchmon`, never root. Wrapper path `/usr/local/bin/churchmon-ctl`, units file `/etc/churchmon/units`, line format `<name> <systemd|docker> <target> [restart]`, name regex `^[A-Za-z0-9_.-]+$`.
- Join codes: random 32 url-safe chars, valid 15 minutes, single use.
- Supported hosts for ssh checks: systemd + bash (Debian/Ubuntu, RHEL/Rocky/Alma). Others: script exits with a clear message.
- UI in Arabic (RTL) and English; default language chosen in setup wizard.
- License MIT.
- Copy-ready commands shown in the UI must work pasted as one line.

## Review Focus

1. Join code reused or expired: second POST / script fetch must return 410 and change nothing. (Task 5 test `test_join_code_single_use`, `test_join_code_expired`.)
2. Server reinstalled (host key changed): checks show "server identity changed", never silently re-pin. (Task 4 test `test_host_key_mismatch_reports_identity_changed`.)
3. Hostile service names in discovery report (`; rm -rf`, spaces, unicode): rejected server-side and by the wrapper. (Task 3 wrapper test `test_rejects_bad_names`, Task 5 `test_report_rejects_bad_names`.)
4. Restart for a service the host does not allow: dashboard hides the button and the API returns 403 even if the DB says allowed. (Task 6 test `test_restart_refused_when_host_list_disallows`.)
5. Dashboard restarted mid-check or DB missing: app creates schema on start, keeps key and cert across restarts. (Task 1 `test_init_idempotent`, Task 2 `test_tls_and_ssh_key_persist`.)

---

### Task 1: Project skeleton and storage

**Files:**
- Create: `churchmon/__init__.py`, `churchmon/db.py`, `requirements.txt`, `pyproject.toml` (pytest config only), `tests/test_db.py`, `LICENSE` (MIT), `.gitignore`

**Interfaces:**
- Produces: `db.connect(path: str) -> sqlite3.Connection` (row_factory=Row, foreign keys on, creates schema idempotently).
- Tables: `settings(key PK, value)`, `admin(id=1, pw_hash)`, `servers(id PK, name, ip, host_key, created_at)`, `services(id PK, server_id NULL FK, name, grp, kind CHECK in ('http','tcp','systemd','docker'), target, host, port, url, contains, monitored INT, restart_allowed INT)`, `join_codes(code PK, server_id, purpose CHECK in ('join','allow_restart'), expires_at, used INT)`, `results(service_id, ts, ok INT, detail)`, `audit(ts, actor, action, target, outcome)`, `groups(id PK, name, ok_text, warn_text, bad_text, fix_text, ord)`.
- `db.seed_groups(conn)` inserts generic starter groups once (Website, Members system, Database, Messaging, Remote access, Backups, Servers) with neutral sentences.

- [ ] Step 1: Tests `test_init_idempotent` (connect twice on same temp file, tables exist, no error) and `test_seed_groups_once` (seed twice gives 7 rows).
- [ ] Step 2: Run `pytest tests/test_db.py -v`, expect FAIL (module missing).
- [ ] Step 3: Implement `churchmon/db.py`.
- [ ] Step 4: Run tests, expect PASS.
- [ ] Step 5: Commit `feat: storage schema`.

### Task 2: First-run setup, TLS, SSH key, login

**Files:**
- Create: `churchmon/bootstrap.py`, `churchmon/auth.py`, `churchmon/cli.py`, `tests/test_auth.py`

**Interfaces:**
- `bootstrap.ensure_tls(dir: Path) -> str` creates `cert.pem`/`key.pem` once (RSA 2048 or EC P-256, 10 years, SAN = hostname + IPs from env `PUBLIC_HOSTS` if set), returns SHA-256 fingerprint hex.
- `bootstrap.ensure_ssh_key(dir: Path) -> str` runs `ssh-keygen -t ed25519 -N ""` once, returns public key line.
- `auth.set_password(conn, pw: str)`, `auth.verify(conn, pw) -> bool` (argon2), `auth.is_setup(conn) -> bool`.
- Session: signed cookie `cm_session` (HttpOnly, Secure, SameSite=Strict, 12 h), secret in settings `session_secret` generated on first run. CSRF: header `X-CSRF` must equal cookie `cm_csrf` on every non-GET.
- Login rate limit: 5 failures per IP per 15 min then 429.
- `python -m churchmon.cli reset-admin` prompts for a new password (stdin, no echo).
- FastAPI dependency `auth.require_admin`.

- [ ] Step 1: Tests: `test_setup_then_login`, `test_wrong_password_429_after_5`, `test_post_without_csrf_403`, `test_setup_refused_once_done`, `test_tls_and_ssh_key_persist` (call ensure_* twice, same fingerprint/key).
- [ ] Step 2: Run, expect FAIL.
- [ ] Step 3: Implement.
- [ ] Step 4: Run, expect PASS.
- [ ] Step 5: Commit `feat: setup wizard backend, login, TLS and SSH key`.

### Task 3: Host wrapper `churchmon-ctl`

**Files:**
- Create: `host/churchmon-ctl` (adapted from `ikoc-ctl`), `tests/test_wrapper.py`

**Interfaces:**
- Input `SSH_ORIGINAL_COMMAND`: `status <name>` | `restart <name>` | `list`. Env `CHURCHMON_UNITS` overrides units path (tests only).
- `status` prints `active`/`inactive` (systemd via `systemctl is-active`) or `true`/`false` (docker via `sudo -n docker inspect -f {{.State.Running}}`).
- `restart` requires trailing `restart` flag; systemd uses `sudo -n systemctl restart`, docker `sudo -n docker restart`. Prints `restarted`.
- `list` prints units file lines verbatim.
- Exit codes as in `ikoc-ctl` (2 usage, 3 unknown, 4 bad config, 5 not allowed). Drop `exec` kind.

- [ ] Step 1: Tests run the script with Git Bash/bash, temp units file and stub `sudo`/`systemctl`/`docker` on PATH: `test_status_systemd`, `test_status_docker`, `test_restart_refused_without_flag` (exit 5), `test_restart_allowed`, `test_list`, `test_rejects_bad_names` (`a;b`, `a b`, `../x`, empty → exit 2), `test_unknown` (exit 3).
- [ ] Step 2: Run, expect FAIL.
- [ ] Step 3: Implement.
- [ ] Step 4: Run, expect PASS.
- [ ] Step 5: Commit `feat: host wrapper`.

### Task 4: Check engine and poller

**Files:**
- Create: `churchmon/checks.py` (adapted), `churchmon/poller.py`, `tests/test_checks.py`

**Interfaces:**
- `checks.run_check(svc: Row, server: Row|None) -> tuple[bool, str]` for kinds http, tcp, systemd, docker. SSH kinds call `ssh -i /data/ssh/id_ed25519 -o BatchMode=yes -o StrictHostKeyChecking=yes -o UserKnownHostsFile=<tmp file with server.host_key> churchmon@<ip> "status <target-name>"`.
- On host key mismatch (ssh stderr contains `REMOTE HOST IDENTIFICATION HAS CHANGED` or `Host key verification failed`) return `(False, "identity_changed")`.
- `checks.ssh_ctl(server, command: str) -> tuple[str, str, int]` shared by status/restart/list.
- `poller.run_once(conn)` checks every `monitored=1` service concurrently (limit 10), inserts into `results`, deletes results older than 24 h. `poller.loop(conn, interval=60)`.
- `poller.status(conn) -> dict` returns per service `{ok, detail, since}` (since = first ts of current streak) and per group worst-of: `ok` all ok, `bad` all down, `warn` some down.

- [ ] Step 1: Tests: `test_http_contains`, `test_tcp_closed_port`, `test_host_key_mismatch_reports_identity_changed` (monkeypatch subprocess), `test_group_rollup_worst_of`, `test_since_streak`, `test_results_pruned_24h`.
- [ ] Step 2: Run, expect FAIL.
- [ ] Step 3: Implement.
- [ ] Step 4: Run, expect PASS.
- [ ] Step 5: Commit `feat: checks and poller`.

### Task 5: Join, allow-restart and uninstall flows

**Files:**
- Create: `churchmon/join.py`, `host/join.sh.tmpl`, `host/allow-restart.sh.tmpl`, `host/uninstall.sh`, `tests/test_join.py`

**Interfaces:**
- `join.new_code(conn, server_id: int|None, purpose: str) -> str`.
- `join.render_script(conn, code: str, base_url: str) -> bytes` fills template with `{CODE}`, `{BASE_URL}`, `{PUBKEY}`, `{CERT_SHA256}`, `{WRAPPER}` (wrapper file content inlined).
- `join.command(base_url, code, script_bytes) -> str` returns
  `curl -fsSLk {base}/join/{code}/script -o join.sh && echo "{sha256}  join.sh" | sha256sum -c && sudo bash join.sh`.
- Routes: `GET /join/{code}/script` (no login; 410 if used/expired; does not consume), `POST /join/{code}/report` JSON `{hostname, ip, host_key, services:[{name, kind, target}], ports:[int]}` consumes code, upserts server by host_key (rerun = update, no duplicate), inserts services `monitored=0`, ports as `tcp` services `monitored=0`.
- join.sh: refuse without systemd/bash; create system user `churchmon` (no password, shell `/bin/sh`); install wrapper; `authorized_keys` line `restrict,command="/usr/local/bin/churchmon-ctl" {PUBKEY}`; sudoers drop-in `/etc/sudoers.d/churchmon` validated with `visudo -cf` allowing only `systemctl is-active *`, `systemctl restart *`, `docker inspect *`, `docker restart *` (wrapper restricts names); discover `systemctl list-units --type=service --state=running --no-legend`, `docker ps --format '{{.Names}}'`, `ss -ltnH`; write all as status-only lines; read `/etc/ssh/ssh_host_ed25519_key.pub`; POST report with `curl --cacert` of pinned fingerprint check (`--pinnedpubkey` not usable for self-signed cert hash; use `openssl s_client` fingerprint compare before POST).
- allow-restart.sh: takes code; fetches allowed names from `GET /join/{code}/names`; rewrites only those lines adding/removing `restart`; reports back `POST /join/{code}/done`; dashboard then runs `list` and stores `restart_allowed` from it.
- uninstall.sh: removes user, sudoers file, wrapper, `/etc/churchmon`.

- [ ] Step 1: Tests: `test_join_code_single_use`, `test_join_code_expired`, `test_command_checksum_matches_script`, `test_report_creates_server_and_services`, `test_rejoin_same_host_key_updates`, `test_report_rejects_bad_names`; `test_join_script_shellcheck` (skip if `shellcheck` absent).
- [ ] Step 2: Run, expect FAIL.
- [ ] Step 3: Implement.
- [ ] Step 4: Run, expect PASS.
- [ ] Step 5: Commit `feat: one-command server join`.

### Task 6: Admin API

**Files:**
- Create: `churchmon/app.py` (factory `create_app(data_dir: Path, poll: bool=True)`), `churchmon/api.py`, `tests/test_api.py`

**Interfaces (all require admin + CSRF except setup/login/health/join):**
- `POST /api/setup {church_name, password, lang}`, `POST /api/login`, `POST /api/logout`, `GET /health`.
- `GET /api/status` → groups and services from `poller.status`.
- `POST /api/servers {name}` → `{server_id, command}`; `DELETE /api/servers/{id}` → `{uninstall_command}` and removes rows.
- `PATCH /api/services/{id} {monitored?, grp?, name?}`.
- `POST /api/services {name, grp, kind: tcp|http, host?, port?, url?, contains?}` simple checks (validate port 1-65535, url http/https).
- `POST /api/servers/{id}/allow-restart {service_ids: [...]}` → `{command}`.
- `POST /api/restart/{service_id}`: runs `list` first; refuses 403 unless host line has `restart`; writes audit.
- `GET/PUT /api/groups`, `GET /api/audit?limit=50`, `POST /api/servers/{id}/rejoin` → new join command.
- uvicorn serves HTTPS on 8443 with cert from Task 2 and HTTP on 8080 (page only behind proxy; join routes HTTPS only).

- [ ] Step 1: Tests with TestClient: `test_restart_refused_when_host_list_disallows`, `test_restart_audited`, `test_simple_check_validation`, `test_requires_login`, `test_delete_server_returns_uninstall`.
- [ ] Step 2: Run, expect FAIL.
- [ ] Step 3: Implement.
- [ ] Step 4: Run, expect PASS.
- [ ] Step 5: Commit `feat: admin API`.

### Task 7: Web page

**Files:**
- Create: `churchmon/ui/index.html` (adapted from old `ui/index.html`, topology/sites/GoldenGate removed), `churchmon/ui/i18n.js` (`ar` and `en` dictionaries), `tests/test_ui.py`

**Screens:** setup wizard, login, overview (group cards, service rows with "down since" and 24 h strip, restart with confirm), Add server (name → command with Copy button → waits polling for report → checklist of discovered services), Add check form, server page (rejoin, allow restart, remove), Groups editor, Audit.
- All buttons `type="button"`; `dir="rtl"` when `ar`; identity_changed shown as "Server identity changed — re-join".

- [ ] Step 1: Test `test_ui_served_and_no_church_strings` (GET `/` 200; page text contains none of: `uaecoptics`, `shababdb`, `192.168.`, `stantony`, `WhatsApp`), `test_i18n_keys_match` (same key set in ar and en).
- [ ] Step 2: Run, expect FAIL.
- [ ] Step 3: Implement.
- [ ] Step 4: Run tests PASS, then manual run via `docker compose up` and click through every screen in the browser in both languages.
- [ ] Step 5: Commit `feat: dashboard page`.

### Task 8: Packaging and docs

**Files:**
- Create: `Dockerfile`, `docker-compose.yml` (ports 8443/8080, volume `./data:/data`, healthcheck), `install.sh`, `README.md` (en) and `README.ar.md`, `.github/workflows/image.yml` (build + push `ghcr.io/<owner>/church-monitor` on tag, run pytest first)

**install.sh:** checks Docker and compose plugin (prints install link if missing), writes compose file into `~/church-monitor`, `docker compose up -d`, prints `https://<lan-ip>:8443`.

- [ ] Step 1: Test `test_install_sh_shellcheck` (skip if absent); `docker build .` succeeds.
- [ ] Step 2: End-to-end on a throwaway Debian VM/LXC: install, setup, join itself, tick a systemd service, allow restart, restart it, remove server, verify uninstall left nothing.
- [ ] Step 3: Commit `chore: packaging and docs`.
