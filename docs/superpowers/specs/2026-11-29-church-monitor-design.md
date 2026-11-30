# Church Monitor — design

Status: draft for approval. Date: 2026-11-29.

## Intent

An open-source monitoring dashboard that any church can install and run without a DevOps
person. One admin opens a web page, sees in plain language whether each system is working,
can press Restart on services that allow it, and can add new servers and services without
editing code or files.

It is a new, separate project. The existing church-specific system (`E:\linkedin\system-handover`)
stays untouched; proven parts are copied from it, not shared:

- check engine (`agent/checks.py`: http, tcp, ssh status/restart)
- dashboard page (`agent/ui/index.html`: cards, plain-language groups, restart confirm)
- host forced-command wrapper (`agent/host/ikoc-ctl`) and its setup script (`setup-host.sh`)

## Who uses it

A church volunteer who is comfortable with a computer and can paste one command into a server
terminal, but is not an engineer. Every screen must make sense to that person.

## Goals

1. **Install in one step** on any Linux machine that has Docker (one `docker compose up` or one
   install command). First visit opens a setup wizard: church name, admin password.
2. **Add a server with one pasted command.** Dashboard shows "Add server", produces a command with
   a one-time code; pasting it on the server registers the server and lists what runs there.
3. **Choose what to monitor** from that discovered list with checkboxes, and choose which
   services may be restarted.
4. **Add simple checks without touching any server**: IP + port (tcp) or a URL with expected text
   (http). For websites, routers, NAS boxes, anything without Linux.
5. **Plain-language status** per group (Website, Database, WhatsApp, ...) as in the current project,
   with editable wording.
6. **Safe restart**: only services allowed on the host itself, behind admin login, logged.

## Non-goals (v1)

- Multiple users or roles (one admin account only, decided).
- An agent program running on each server (approach B, rejected for v1; may come later).
- Oracle-specific checks (SQL, GoldenGate), Cloudflare Worker / failover topology, APEX
  embedding. These stay in the church-specific project.
- Alerts (email/WhatsApp/push). Dashboard only.
- Servers outside the dashboard's network (needs approach B).
- Windows servers for ssh checks (tcp/http checks still work for them).

## Anti-goals

- The dashboard must never hold server root passwords, and must never be able to run arbitrary
  commands on a server. A stolen dashboard may at most read status and restart services the
  host itself allowed.
- No step in install or onboarding may require editing YAML, `.env`, or reading Docker docs.

## Constraints

- Runs as a single Docker container; data in one mounted volume, so backup = copy one folder
  and upgrade = pull new image.
- Must reach monitored servers on SSH port 22 (approach A).
- Open source: no secrets, IPs, or church names in the repository.

## Approaches considered

- **A. Dashboard connects to servers over SSH (chosen).** The join command installs a key that is
  locked to the wrapper, so the dashboard can only ask `status <name>` or `restart <name>`.
  Reuses code that is already tested and pentested; nothing extra runs on servers. Needs port 22
  reachable from the dashboard.
- **B. Small agent on each server reporting to the dashboard.** Works across NAT and firewalls, but
  is a new long-running program to write, update and secure on every server.
- **C. Use Uptime Kuma as-is.** Already does IP/port/URL monitoring well and is easy to install,
  but has no protected restart, no service discovery and no plain-language view, which are
  this project's reason to exist.

The user chose A.

## Design decided with the user

- Separate project; take what is needed from the old one.
- Onboarding by pasting one command (not by typing root credentials into the dashboard).
- One admin account.

## Design (builder's calls, marked)

**Stack (call):** Python + FastAPI (as in the old project), plain HTML/JS page with no build step,
SQLite for state (settings, admin, servers, services, join codes, audit log).

**Login (call):** admin password hashed (argon2 or bcrypt), session cookie (HttpOnly, SameSite=Strict),
CSRF protection on all state-changing requests, rate limit on login. Recovery: a command run on the
dashboard host (`docker compose exec app reset-admin`) because there is no email.

**Join flow:**
1. Admin clicks "Add server", types a name. Dashboard creates a random join code, valid 15 minutes
   and usable once (call), and shows a command such as
   `curl -fsSL http://<dashboard>/join/<code> | sudo bash`.
2. The script: installs the wrapper to `/usr/local/bin/`, adds the dashboard's public key to
   `/root/.ssh/authorized_keys` with `restrict,command=...` (as `setup-host.sh` does today), discovers
   running systemd services, Docker containers and listening ports, and posts the list plus the
   server's SSH host-key fingerprint back to `/join/<code>`.
3. The dashboard pins that host key (no blind trust on later connections) and shows the
   discovered list with checkboxes.
4. Ticked services are written as status-only lines in `/etc/<project>/units` on the host by the
   script. **Restart permission lives on the host (call):** allowing Restart for a service gives the
   admin a second short command to paste, which adds `restart` to that line. This keeps the rule
   "a stolen dashboard cannot widen its own powers". Trade-off: one extra paste per restart change.
   Because units are written at join time, the join script writes every discovered service as
   status-only, and the dashboard only monitors the ticked ones.
5. Re-running the join command on the same server updates it; it never duplicates.

**Removing a server:** dashboard shows an uninstall command that removes the key, wrapper and units file.

**Simple checks:** form with name, group, type (port or web address), host/port or URL, expected text.

**Groups and wording:** a starter set (Website, Members system, Database, Messaging, Remote access,
Backups, Servers) with the old project's plain sentences; admin can rename groups and edit sentences.

**Dashboard page:** reuse the old card layout and restart confirmation; drop topology, sites and
GoldenGate panels.

**Install (call):** repository ships `docker-compose.yml` and a one-line `install.sh` that checks
Docker, pulls the image, starts it, and prints the address. Image published to GitHub Container
Registry. Default port 8080; HTTPS left to the church's reverse proxy, documented.

**License (call):** MIT.

## Decisions from the design review (all builder's calls, user said to proceed)

1. **Join command integrity.** The dashboard serves HTTPS on first run with a self-signed certificate
   it generates (HTTP stays available only for the page behind a reverse proxy). The join command
   downloads the script, checks its SHA-256 (printed inside the command), then runs it:
   `curl -fsSLk https://<dashboard>/join/<code> -o join.sh && echo "<sha256>  join.sh" | sha256sum -c && sudo bash join.sh`.
   The dashboard's public key and the pinned dashboard certificate fingerprint are inside the
   script, so the checksum covers them. The script's POST back is authenticated by the one-time code.
2. **Host account.** Not root. The script creates a locked system user `churchmon` with no password;
   its `authorized_keys` line is `restrict,command="/usr/local/bin/churchmon-ctl"`. A sudoers drop-in
   lets that user run only `systemctl is-active|restart <unit>` and `docker inspect|restart <name>`
   for names in the units file (the wrapper checks the file before calling sudo). Works where root
   SSH login is disabled.
3. **Supported hosts.** Linux with systemd and bash: Debian/Ubuntu, RHEL/Rocky/Alma. Alpine and
   non-systemd hosts are not supported for SSH checks (tcp/http still work). Script refuses clearly.
4. **Wrapper.** Adapted from `ikoc-ctl`: actions `status <name>`, `restart <name>`, `list` (prints the
   units file so the dashboard always shows the host's real restart permissions, no drift). Kinds:
   `systemd`, `docker`. Discovered listening ports become dashboard-side tcp checks, not wrapper calls.
5. **Allow-restart command.** Same pattern as the join command: one-time code, checksum, and it only
   edits the units line for named services. Dashboard re-reads `list` afterwards.
6. **Keys.** Dashboard SSH key pair generated on first run, stored in the data volume (restoring the
   volume keeps it). Host key pinned at join; if a server is reinstalled the dashboard shows
   "server identity changed" and offers "re-join", which issues a new join command. No silent re-pin.
7. **Dashboard host itself.** Treated as any other server: the admin runs the join command on it and
   the container reaches it through its LAN IP. Default bridge networking.
8. **Status model.** Latest result per service plus "down since" timestamp and last 24 h of
   results for a small history strip. Group status = worst service in the group. Each group has
   three editable sentences (ok / warn / bad) and one "what to do" line, as in the old project.
9. **Starter text.** Rewritten generically; nothing church-specific (no names, IPs, WhatsApp) is
   copied. Review this explicitly before release.
10. **Languages.** Arabic (RTL) and English, switchable, both shipped in v1.

## Left to the builder

Database schema, page layout details, check intervals, discovery filters (which systemd units are
"interesting"), test strategy, README wording.
