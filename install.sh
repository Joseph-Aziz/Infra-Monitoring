#!/usr/bin/env bash
# Infra Monitor installer: checks Docker, writes ~/infra-monitor/docker-compose.yml, starts it.
set -euo pipefail

IMAGE="${INFRAMON_IMAGE:-ghcr.io/joseph-aziz/infra-monitor:latest}"
DIR="${INFRAMON_DIR:-$HOME/infra-monitor}"
HTTPS_PORT="${INFRAMON_HTTPS_PORT:-8443}"
HTTP_PORT="${INFRAMON_HTTP_PORT:-8080}"

if ! command -v docker >/dev/null 2>&1; then
  echo "Docker is not installed. Install it first: https://docs.docker.com/engine/install/" >&2
  exit 1
fi
if ! docker compose version >/dev/null 2>&1; then
  echo "The Docker Compose plugin is missing. Install it: https://docs.docker.com/compose/install/linux/" >&2
  exit 1
fi

mkdir -p "$DIR/data"
cat > "$DIR/docker-compose.yml" <<COMPOSE
services:
  app:
    image: ${IMAGE}
    restart: unless-stopped
    ports:
      - "${HTTPS_PORT}:8443"
      - "${HTTP_PORT}:8080"
    environment:
      INFRAMON_HTTPS_PORT: "${HTTPS_PORT}"
    volumes:
      - ./data:/data
    healthcheck:
      test: ["CMD", "python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=4).status == 200 else 1)"]
      interval: 30s
      timeout: 5s
      retries: 3
      start_period: 20s
COMPOSE

cd "$DIR"
docker compose pull
docker compose up -d

ip="$(ip -4 route get 1.1.1.1 2>/dev/null | awk '{for (i = 1; i < NF; i++) if ($i == "src") { print $(i+1); exit }}')"
[ -n "$ip" ] || ip="$(hostname -I 2>/dev/null | awk '{print $1}')"
echo
echo "Infra Monitor is starting."
echo "Open https://${ip:-<this-machine-ip>}:${HTTPS_PORT} and complete the setup."
echo "Your browser will warn about the self-signed certificate; that is expected."
