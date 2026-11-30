#!/usr/bin/env bash
# Church Monitor: remove everything the join command installed on this server.
set -euo pipefail

[ "$(id -u)" -eq 0 ] || { echo "churchmon: run this with sudo" >&2; exit 1; }

if id churchmon >/dev/null 2>&1; then
  pkill -u churchmon 2>/dev/null || true
  userdel -r churchmon 2>/dev/null || userdel churchmon
fi
rm -f /etc/sudoers.d/churchmon /usr/local/bin/churchmon-ctl
rm -rf /etc/churchmon
echo "Church Monitor has been removed from this server."
