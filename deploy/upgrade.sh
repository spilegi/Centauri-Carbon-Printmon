#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# PrintGuard upgrade script — apply a new version of the code in place.
#
# Usage (as root, from a checkout of the NEW version):
#   sudo deploy/upgrade.sh
#
# What it does:
#   1. stops the service
#   2. backs up the database (SQLite online-backup API) to
#      /var/lib/printguard/backups/
#   3. rsyncs the new backend code and frontend build into /opt/printguard
#   4. installs any changed python dependencies into the existing venv
#   5. restarts the service (migrations run automatically at startup)
#
# Rollback: stop the service, restore the backup over printguard.db, and
# rsync the previous code version back into /opt/printguard, then start.
# ---------------------------------------------------------------------------
set -euo pipefail

SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
INSTALL_DIR="/opt/printguard"
DATA_DIR="/var/lib/printguard"
SERVICE_USER="printguard"
SERVICE_GROUP="printguard"

log()  { printf '\033[1;32m[upgrade]\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[upgrade]\033[0m %s\n' "$*"; }
die()  { printf '\033[1;31m[upgrade]\033[0m %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "run as root (sudo deploy/upgrade.sh)"
[ -d "$INSTALL_DIR/backend" ] || die "no existing installation at $INSTALL_DIR — run deploy/install.sh first"

# --- 1. stop -----------------------------------------------------------------
if systemctl is-active --quiet printguard.service; then
    log "stopping printguard"
    systemctl stop printguard.service
fi

# --- 2. database backup ----------------------------------------------------------
BACKUP_DIR="$DATA_DIR/backups"
mkdir -p "$BACKUP_DIR"
TS="$(date +%Y%m%d-%H%M%S)"
if [ -f "$DATA_DIR/printguard.db" ]; then
    log "backing up database to $BACKUP_DIR/printguard-$TS.db"
    python3 - "$DATA_DIR/printguard.db" "$BACKUP_DIR/printguard-$TS.db" <<'PYEOF'
import sqlite3, sys
src = sqlite3.connect(sys.argv[1])
dst = sqlite3.connect(sys.argv[2])
with dst:
    src.backup(dst)
src.close(); dst.close()
PYEOF
    # keep only the 10 most recent backups
    ls -1t "$BACKUP_DIR"/printguard-*.db 2>/dev/null | tail -n +11 | xargs -r rm -f
fi

# --- 3. new code -------------------------------------------------------------------
log "installing new code"
rsync -a --delete \
    --exclude '.venv/' --exclude '__pycache__/' --exclude '*.pyc' \
    --exclude '.pytest_cache/' \
    "$SRC_DIR/backend/" "$INSTALL_DIR/backend/"
mkdir -p "$INSTALL_DIR/docs"
rsync -a "$SRC_DIR/docs/" "$INSTALL_DIR/docs/" 2>/dev/null || true
[ -f "$SRC_DIR/README.md" ] && cp -f "$SRC_DIR/README.md" "$INSTALL_DIR/README.md"

if [ -f "$SRC_DIR/frontend/dist/index.html" ]; then
    log "installing frontend build"
    mkdir -p "$INSTALL_DIR/frontend"
    rsync -a --delete "$SRC_DIR/frontend/dist/" "$INSTALL_DIR/frontend/dist/"
elif [ -d "$INSTALL_DIR/frontend/dist" ]; then
    warn "no frontend/dist in source — keeping the existing build"
fi

# --- 4. dependencies ------------------------------------------------------------------
log "syncing python dependencies"
VPY="$INSTALL_DIR/backend/.venv/bin/python"
[ -x "$VPY" ] || die "venv missing at $INSTALL_DIR/backend/.venv — run deploy/install.sh"
"$INSTALL_DIR/backend/.venv/bin/pip" install --quiet --disable-pip-version-check \
    -r "$INSTALL_DIR/backend/requirements.txt"

chown -R "$SERVICE_USER:$SERVICE_GROUP" "$DATA_DIR" "$INSTALL_DIR"

# --- 5. restart -------------------------------------------------------------------------
log "restarting printguard"
systemctl daemon-reload
systemctl start printguard.service
sleep 2
if systemctl is-active --quiet printguard.service; then
    log "upgrade complete. journalctl -u printguard -f to watch startup."
else
    warn "service not active — check: journalctl -u printguard -n 50"
    exit 1
fi