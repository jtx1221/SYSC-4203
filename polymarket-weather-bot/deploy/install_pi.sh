#!/usr/bin/env bash
# Install (or update) wxbot as a service that starts at boot, on a Raspberry Pi or any
# Debian-family Linux with systemd. Run it as your normal user, not root; it uses sudo where needed:
#
#     bash deploy/install_pi.sh
#
# Safe to run again after `git pull`: it refreshes the packages, re-runs the tests and restarts
# the service. Trading mode comes from config.toml (paper unless you change it).
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RUN_USER="$(id -un)"
UNIT=/etc/systemd/system/wxbot.service

say() { printf '\n==> %s\n' "$*"; }
die() { printf '\nERROR: %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" -ne 0 ] || die "run this as your normal user (it calls sudo itself), not as root"
case "$APP_DIR" in *[[:space:]]*) die "move the project to a folder path without spaces (now: $APP_DIR)";; esac
command -v systemctl >/dev/null || die "systemd is required"
[ -f "$APP_DIR/wxbot/__main__.py" ] || die "cannot find the wxbot package next to this script"

say "Checking Python (3.11 or newer is required)"
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' \
  || die "found $(python3 --version 2>&1); use Raspberry Pi OS Bookworm (64-bit) or newer"
python3 --version
case "$(uname -m)" in
  aarch64|x86_64) ;;
  *) echo "Note: $(uname -m) is a 32-bit system; the 64-bit OS is recommended (faster numpy installs)." ;;
esac

say "Creating the Python environment in $APP_DIR/.venv"
if [ ! -x "$APP_DIR/.venv/bin/python" ]; then
  if ! python3 -m venv "$APP_DIR/.venv" 2>/dev/null; then
    rm -rf "$APP_DIR/.venv"
    sudo apt-get update
    sudo apt-get install -y python3-venv
    python3 -m venv "$APP_DIR/.venv"
  fi
fi
"$APP_DIR/.venv/bin/python" -m pip install --upgrade --quiet pip
"$APP_DIR/.venv/bin/python" -m pip install --quiet -r "$APP_DIR/requirements.txt" pytest

say "Running the test suite (nothing is installed as a service unless every test passes)"
(cd "$APP_DIR" && .venv/bin/python -m pytest -q -p no:cacheprovider)

say "Checking the system clock (the bot will not trade while it is wrong)"
if command -v timedatectl >/dev/null; then
  if [ "$(timedatectl show -p NTPSynchronized --value 2>/dev/null || true)" != "yes" ]; then
    echo "Clock not yet synchronised; turning on network time."
    sudo timedatectl set-ntp true || true
  else
    echo "Clock is synchronised."
  fi
fi

say "Installing the wxbot service for user $RUN_USER"
mkdir -p "$APP_DIR/data"
tmp="$(mktemp)"
trap 'rm -f "$tmp"' EXIT
sed -e "s|@USER@|$RUN_USER|g" -e "s|@APP_DIR@|$APP_DIR|g" "$APP_DIR/deploy/wxbot.service" > "$tmp"
sudo install -m 644 -o root -g root "$tmp" "$UNIT"
sudo systemctl daemon-reload
sudo systemctl enable wxbot
sudo systemctl restart wxbot

say "Waiting for the dashboard to come up"
read -r PORT DATA_DIR < <(cd "$APP_DIR" && .venv/bin/python -c \
  'from pathlib import Path; from wxbot.config import load_config; c = load_config(); print(c.dashboard.port, Path(c.bot.db_path).resolve().parent)') \
  || die "could not read config.toml; fix it, then: sudo systemctl restart wxbot"
up=no
for _ in $(seq 1 90); do
  if "$APP_DIR/.venv/bin/python" -c 'import sys, urllib.request; urllib.request.urlopen(f"http://127.0.0.1:{sys.argv[1]}/static/style.css", timeout=2)' "$PORT" 2>/dev/null; then
    up=yes
    break
  fi
  sleep 1
done
systemctl is-active --quiet wxbot || die "the service stopped; see: journalctl -u wxbot -n 50 --no-pager"
[ "$up" = yes ] || die "the dashboard did not answer on port $PORT; see: journalctl -u wxbot -n 50 --no-pager"
echo "Service: running, and it starts automatically at boot."
KEY_FILE="$DATA_DIR/dashboard.key"
IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
if [ -s "$KEY_FILE" ]; then
  echo "Dashboard link (keep it private: it contains the access key):"
  echo "    http://${IP:-<pi-ip-address>}:$PORT/?key=$(cat "$KEY_FILE")"
else
  echo "The dashboard key comes from WXBOT_DASHBOARD_KEY in /etc/wxbot.env; the link is"
  echo "    http://${IP:-<pi-ip-address>}:$PORT/?key=<that key>"
fi
cat <<MSG

Useful commands:
    systemctl status wxbot              is it running?
    journalctl -u wxbot -f              live log (Ctrl+C to stop watching)
    sudo systemctl restart wxbot        restart after changing config.toml
    git pull && bash deploy/install_pi.sh    update to the latest code
MSG
