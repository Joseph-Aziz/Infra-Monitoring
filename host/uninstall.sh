#!/usr/bin/env bash
# Infra Monitor: remove everything the join command installed on this server.
# Also removes artifacts from before the rename (legacy "churchmon" names).
set -euo pipefail

[ "$(id -u)" -eq 0 ] || { echo "inframon: run this with sudo" >&2; exit 1; }

for u in inframon churchmon; do
  if id "$u" >/dev/null 2>&1; then
    pkill -u "$u" 2>/dev/null || true
    userdel -r "$u" 2>/dev/null || userdel "$u"
  fi
done
rm -f /etc/sudoers.d/inframon /usr/local/bin/inframon-ctl
rm -f /etc/sudoers.d/churchmon /usr/local/bin/churchmon-ctl
rm -rf /etc/inframon /etc/churchmon
echo "Infra Monitor has been removed from this server."
