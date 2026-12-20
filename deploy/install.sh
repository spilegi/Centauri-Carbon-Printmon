#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# PrintGuard installer — native Debian install (no Docker).
#
# Target: Debian 13 (trixie). Also works on recent Debian/Ubuntu with
# python3 >= 3.11. Idempotent: safe to re-run; existing data and settings
# are preserved (the database is never touched unless missing).
#
# Usage (as root, from a checkout of this repository):
#   sudo deploy/install.sh
#
# What it does:
#   1. installs system packages (python3, python3-venv, ffmpeg)
#   2. creates the unprivileged 'printguard' system user
#   3. installs code to /opt/printguard and data to /var/lib/printguard
#   4. builds frontend/dist if node+npm are available (warns otherwise)
#   5. creates a venv and installs backend requirements
#   6. installs and enables the systemd unit, starts the service
# ---------------------------------------------------------------------------
set -euo pipefail

SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
INSTALL_DIR="/opt/printguard"
DATA_DIR="/var/lib/printguard"
SERVICE_USER="printguard"
SERVICE_GROUP="printguard"
PYTHON_BIN="${PYTHON_BIN:-python3}"

log()  { printf '\033[1;32m[install]\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[install]\033[0m %s\n' "$*"; }
die()  { printf '\033[1;31m[install]\033[0m %s\n' "$*" >&2; exit 1; }

# --- preflight --------------------------------------------------------------
[ "$(id -u)" -eq 0 ] || die "run as root (sudo deploy/install.sh)"
command -v "$PYTHON_BIN" >/dev/null || die "python3 not found"
PY_VER="$("$PYTHON_BIN" -c 'import sys; print("%d.%d" % sys.version_info[:2])')"
"$PYTHON_BIN" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' \
    || die "Python >= 3.11 required (found $PY_VER)"

# --- 1. system packages -----------------------------------------------------
log "installing system packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq --no-install-recommends \
    "$PYTHON_BIN" python3-venv ffmpeg ca-certificates rsync >/dev/null

# --- 2. service user ----------------------------------------------------------
if ! getent group "$SERVICE_GROUP" >/dev/null; then
    groupadd --system "$SERVICE_GROUP"
fi
if ! id -u "$SERVICE_USER" >/dev/null 2>&1; then
    useradd --system --gid "$SERVICE_GROUP" --home-dir "$DATA_DIR" \
        --shell /usr/sbin/nologin "$SERVICE_USER"
    log "created system user $SERVICE_USER"
fi

# --- 3. code ------------------------------------------------------------------
log "installing code to $INSTALL_DIR"
mkdir -p "$INSTALL_DIR"
# backend (exclude venv/caches — rebuilt below)
rsync -a --delete \
    --exclude '.venv/' --exclude '__pycache__/' --exclude '*.pyc' \
    --exclude '.pytest_cache/' \
    "$SRC_DIR/backend/" "$INSTALL_DIR/backend/"
# docs + checklist
mkdir -p "$INSTALL_DIR/docs"
rsync -a "$SRC_DIR/docs/" "$INSTALL_DIR/docs/" 2>/dev/null || true
[ -f "$SRC_DIR/README.md" ] && cp -f "$SRC_DIR/README.md" "$INSTALL_DIR/README.md"

# --- 4. frontend ---------------------------------------------------------------
if [ -f "$SRC_DIR/frontend/dist/index.html" ]; then
    log "using prebuilt frontend/dist"
    mkdir -p "$INSTALL_DIR/frontend"
    rsync -a --delete "$SRC_DIR/frontend/dist/" "$INSTALL_DIR/frontend/dist/"
elif command -v npm >/dev/null && command -v node >/dev/null; then
    log "building frontend (node $(node --version))"
    ( cd "$SRC_DIR/frontend" && npm install --no-audit --no-fund && npm run build )
    mkdir -p "$INSTALL_DIR/frontend"
    rsync -a --delete "$SRC_DIR/frontend/dist/" "$INSTALL_DIR/frontend/dist/"
else
    warn "node/npm not found and no frontend/dist — installing API-only."
    warn "Build later:  cd frontend && npm install && npm run build"
    warn "            && sudo deploy/upgrade.sh"
fi

# --- 5. python venv + deps ------------------------------------------------------
log "creating venv and installing dependencies"
if [ ! -x "$INSTALL_DIR/backend/.venv/bin/python" ]; then
    "$PYTHON_BIN" -m venv "$INSTALL_DIR/backend/.venv"
fi
"$INSTALL_DIR/backend/.venv/bin/pip" install --quiet --disable-pip-version-check \
    --upgrade pip
"$INSTALL_DIR/backend/.venv/bin/pip" install --quiet --disable-pip-version-check \
    -r "$INSTALL_DIR/backend/requirements.txt"

# --- 6. data dir -----------------------------------------------------------------
log "preparing data dir $DATA_DIR"
mkdir -p "$DATA_DIR"
chown -R "$SERVICE_USER:$SERVICE_GROUP" "$DATA_DIR" "$INSTALL_DIR"

# --- 7. systemd -------------------------------------------------------------------
log "installing systemd unit"
install -m 0644 "$SRC_DIR/deploy/printguard.service" /etc/systemd/system/printguard.service
systemctl daemon-reload
systemctl enable --now printguard.service

sleep 2
if systemctl is-active --quiet printguard.service; then
    log "PrintGuard is running."
else
    warn "service not active yet — check: journalctl -u printguard -n 50"
fi

cat <<EOF

===========================================================================
 PrintGuard installed.

   Web UI:    http://<this-host>:8099/
   Login:     admin / (PRINTGUARD_ADMIN_PASSWORD, or the generated
              password printed once in the logs below)

   journalctl -u printguard -f        # live logs
   systemctl restart printguard       # apply env changes
   Data dir:  $DATA_DIR (database, media, uploads)
   Code dir:  $INSTALL_DIR

 To choose your own admin password before first login:
   sudo mkdir -p /etc/systemd/system/printguard.service.d
   printf '[Service]\\nEnvironment=PRINTGUARD_ADMIN_PASSWORD=yourpass\\n' \\
       > /etc/systemd/system/printguard.service.d/password.conf
   sudo systemctl daemon-reload && sudo systemctl restart printguard
===========================================================================
EOF

# show the generated password if one was created on first boot
journalctl -u printguard.service -n 40 --no-pager 2>/dev/null \
    | grep -i "generated admin password" || true