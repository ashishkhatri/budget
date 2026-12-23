#!/usr/bin/env bash
# Install or update Budget on a Debian/Ubuntu machine or container (run as root).
#
#   curl -fsSL https://raw.githubusercontent.com/ashishkhatri/budget/main/install/linux.sh | bash
#
# or, from a downloaded copy of the project:  bash install/linux.sh
#
# Code goes to /opt/budget, data to /var/lib/budget (kept across updates), and a "budget"
# systemd service listens on port 8765. Run it again to update to the latest release;
# `budget-update` does the same.
#
# Options (environment variables):
#   BUDGET_VERSION=v0.2.0   install a specific release tag (default: latest release)
#   BUDGET_PORT=8765        port to listen on
#   BUDGET_REPO=owner/repo  install from a fork
set -euo pipefail

REPO="${BUDGET_REPO:-ashishkhatri/budget}"
APP=/opt/budget
DATA=/var/lib/budget
PORT="${BUDGET_PORT:-8765}"

say() { printf '\033[1;32m==\033[0m %s\n' "$*"; }
die() { printf '\033[1;31m!!\033[0m %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "Run this as root (or with sudo)."
command -v apt-get >/dev/null || die "This installer needs a Debian or Ubuntu system. For anything else, use Docker."
if command -v pveversion >/dev/null 2>&1 && [ "${BUDGET_ALLOW_PVE_HOST:-0}" != "1" ]; then
  die "This is a Proxmox host. Don't install Budget on the host itself; run this instead, which creates a container for it:
   bash -c \"\$(curl -fsSL https://raw.githubusercontent.com/$REPO/main/install/proxmox.sh)\"
   To update an existing Budget container from here: pct exec <id> -- budget-update"
fi

say "Installing packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq python3 python3-venv curl ca-certificates tar >/dev/null

# Where the code comes from: this checkout, or a release download.
HERE="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd || true)"
TMP=""
if [ -n "$HERE" ] && [ -f "$HERE/../budget/__main__.py" ]; then
  SRC="$(cd "$HERE/.." && pwd)"
  say "Installing from $SRC"
else
  TAG="${BUDGET_VERSION:-}"
  if [ -z "$TAG" ]; then
    TAG="$(curl -fsSL "https://api.github.com/repos/$REPO/releases/latest" 2>/dev/null \
           | sed -n 's/.*"tag_name": *"\([^"]*\)".*/\1/p' | head -n1 || true)"
  fi
  TMP="$(mktemp -d)"
  if [ -n "$TAG" ]; then
    say "Downloading Budget $TAG"
    URL="https://github.com/$REPO/archive/refs/tags/$TAG.tar.gz"
  else
    say "No release found; downloading the main branch"
    URL="https://github.com/$REPO/archive/refs/heads/main.tar.gz"
  fi
  curl -fsSL "$URL" | tar -xz -C "$TMP" || die "Download failed: $URL"
  SRC="$(find "$TMP" -mindepth 1 -maxdepth 1 -type d | head -n1)"
fi

say "Copying the app to $APP"
id budget >/dev/null 2>&1 || useradd --system --home "$DATA" --shell /usr/sbin/nologin budget
mkdir -p "$APP" "$DATA"
# Replace the code but keep the Python environment, so updates are quick.
find "$APP" -mindepth 1 -maxdepth 1 ! -name .venv -exec rm -rf {} +
(cd "$SRC" && tar --exclude=./data --exclude=./.venv --exclude=./.git --exclude='__pycache__' -cf - .) | tar -xf - -C "$APP"
chown -R budget:budget "$DATA"
[ -n "$TMP" ] && rm -rf "$TMP"

say "Setting up Python"
[ -x "$APP/.venv/bin/python" ] || python3 -m venv "$APP/.venv"
"$APP/.venv/bin/pip" install -q --disable-pip-version-check -r "$APP/requirements-server.txt"

say "Starting the service"
sed -e "s|@PORT@|$PORT|" "$APP/install/budget.service" > /etc/systemd/system/budget.service
cat > /usr/local/bin/budget-update <<EOF
#!/usr/bin/env bash
# Update Budget to the latest release (your data is kept).
curl -fsSL https://raw.githubusercontent.com/$REPO/main/install/linux.sh | BUDGET_PORT=$PORT BUDGET_REPO=$REPO bash
EOF
chmod +x /usr/local/bin/budget-update
# Also in /usr/bin: shells from 'pct enter' / 'pct exec' don't search /usr/local/bin.
ln -sf /usr/local/bin/budget-update /usr/bin/budget-update
systemctl daemon-reload
systemctl enable budget >/dev/null 2>&1
systemctl restart budget

for _ in $(seq 1 20); do
  curl -fsS "http://127.0.0.1:$PORT/healthz" >/dev/null 2>&1 && break
  sleep 1
done
curl -fsS "http://127.0.0.1:$PORT/healthz" >/dev/null 2>&1 || die "Budget didn't start. Check: journalctl -u budget -n 50"

IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
VERSION="$("$APP/.venv/bin/python" -c 'import sys; sys.path.insert(0, "/opt/budget"); import budget; print(budget.__version__)')"
say "Budget $VERSION is running at http://${IP:-this-machine}:$PORT"
echo "   Open it to choose the password. Keep it on your home network: don't forward its port."
echo "   Update later with: budget-update"
