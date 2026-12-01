# Infra Monitor

A small dashboard that shows, in plain language, whether the systems your organization depends on
(website, members system, database, messaging, backups, servers) are working. It can also
restart the services you explicitly allow. English and Arabic (RTL).

## Screenshots

![Dashboard](docs/screenshots/dashboard.png)

| Server details | Docker container details |
|---|---|
| ![Server details](docs/screenshots/server-details.png) | ![Docker details](docs/screenshots/docker-details.png) |

## Install

1. **Prepare a Linux machine** with Docker and the Docker Compose plugin.

2. **Run the installer:**

   ```bash
   curl -fsSL https://raw.githubusercontent.com/Joseph-Aziz/Infra-Monitoring/master/install.sh | bash
   ```

   If port 8443 or 8080 is already taken on the host, pick other host ports:

   ```bash
   curl -fsSL https://raw.githubusercontent.com/Joseph-Aziz/Infra-Monitoring/master/install.sh | INFRAMON_HTTPS_PORT=18443 INFRAMON_HTTP_PORT=18080 bash
   ```

   The script writes `~/infra-monitor/docker-compose.yml`, starts the container and prints the dashboard address.

3. **Open `https://<lan-ip>:8443`** in a browser. It will warn about the self-signed certificate; that is expected on first visit.

4. **Complete the setup wizard:** organization name and admin password.

5. **Add your servers** (see [Adding a server](#adding-a-server)).

Data lives in `~/infra-monitor/data`. Backup is copying that folder. To upgrade:

```bash
cd ~/infra-monitor && docker compose pull && docker compose up -d
```

To run from a clone of this repository instead: `docker compose up -d --build`.

## Ports

| Port | Protocol | What it serves |
|------|----------|----------------|
| 8443 | HTTPS (self-signed, generated on first run) | The full dashboard, admin login and API |
| 8080 | plain HTTP | Health checks (`/health`) and a notice pointing to 8443. Admin, login, status and join routes return 404 |

### Behind a reverse proxy

Point the proxy upstream at the **https listener on 8443** (and allow it to accept the
self-signed certificate, or skip upstream verification for that hop). Port 8080 serves health checks and a notice
pointing to 8443: proxying it will not give you the admin interface.

### TLS certificate

The TLS certificate is generated once, on first run, and stored in `data/tls/`. Removing
`data/tls/*` makes a new one on the next start. That changes the certificate fingerprint, so every
server you added must be joined again.

## Adding a server

In the dashboard choose "Add server", give it a name, and paste the command it shows into a
terminal on that server. It needs Linux with systemd and bash (Debian/Ubuntu, RHEL/Rocky/Alma).
The command verifies a checksum, creates a locked `inframon` user whose SSH key can only run the
status/restart wrapper, and lists what runs there. Tick what to monitor. The dashboard host
itself is added the same way, using its LAN address.

Allowing Restart for a service gives you a second short command to paste on that server. The
permission lives on the server, so a compromised dashboard cannot widen its own powers.

To remove a server, use the uninstall command the dashboard shows; it removes the key, wrapper,
sudoers rule and units file.

Simple checks (IP and port, or a web address with expected text) need nothing installed.
The dashboard must be able to reach monitored servers on SSH port 22.

## Forgot the admin password

On the dashboard host:

```
cd ~/infra-monitor && docker compose exec app python -m inframon.cli reset-admin
```

## Development

```
pip install -r requirements.txt
pytest -q
```

## License

MIT. See `LICENSE`.

[العربية](README.ar.md)
