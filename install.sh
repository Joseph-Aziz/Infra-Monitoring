#!/usr/bin/env bash
# Church Monitor installer: checks Docker, writes ~/church-monitor/docker-compose.yml, starts it.
set -euo pipefail

IMAGE="${CHURCHMON_IMAGE:-ghcr.io/OWNER/church-monitor:latest}"
DIR="${CHURCHMON_DIR:-$HOME/church-monitor}"

if [ -z "${CHURCHMON_IMAGE:-}" ] && [[ "$IMAGE" == */OWNER/* ]]; then
  echo "The image owner is not set. Set CHURCHMON_IMAGE (for example ghcr.io/<owner>/church-monitor:latest) or edit OWNER in this script." >&2
  exit 1
fi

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
      - "8443:8443"
      - "8080:8080"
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
echo "Church Monitor is starting."
echo "Open https://${ip:-<this-machine-ip>}:8443 and complete the setup."
echo "Your browser will warn about the self-signed certificate; that is expected."
