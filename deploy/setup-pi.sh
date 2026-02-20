#!/usr/bin/env bash
# AO3 Tracker - Raspberry Pi 5 Setup Script
# Run this on the Pi after cloning the repo.
#
# Prerequisites:
#   - Raspberry Pi OS (64-bit) with Python 3.10+
#   - Tailscale installed and authenticated
#   - HTTPS enabled in Tailscale admin: https://login.tailscale.com/admin/dns
#     (toggle "Enable HTTPS" under DNS settings)
#
# Usage:
#   sudo bash deploy/setup-pi.sh

set -euo pipefail

APP_DIR="/opt/ao3-tracker"
SERVICE_USER="ao3tracker"

# --- Preflight checks ---

if [ "$EUID" -ne 0 ]; then
    echo "ERROR: Run this script with sudo"
    exit 1
fi

if ! command -v tailscale &>/dev/null; then
    echo "ERROR: Tailscale is not installed."
    echo "Install with: curl -fsSL https://tailscale.com/install.sh | sh"
    exit 1
fi

if ! tailscale status &>/dev/null; then
    echo "ERROR: Tailscale is not running or not authenticated."
    echo "Run: sudo tailscale up"
    exit 1
fi

echo "=== AO3 Tracker - Raspberry Pi Setup ==="

# --- Install system dependencies ---

echo "[1/7] Installing system dependencies..."
apt-get update -qq
apt-get install -y -qq python3 python3-venv python3-pip git libxml2-dev libxslt1-dev

# --- Create service user ---

echo "[2/7] Creating service user..."
if ! id "$SERVICE_USER" &>/dev/null; then
    useradd --system --shell /usr/sbin/nologin --home-dir "$APP_DIR" "$SERVICE_USER"
    echo "  Created user: $SERVICE_USER"
else
    echo "  User $SERVICE_USER already exists"
fi

# --- Set up application directory ---

echo "[3/7] Setting up application directory..."
mkdir -p "$APP_DIR"

# Copy application files (assumes script is run from repo root or deploy/ dir)
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_DIR="$(dirname "$SCRIPT_DIR")"

# If running from deploy/, go up one level
if [ "$(basename "$SCRIPT_DIR")" = "deploy" ]; then
    REPO_DIR="$SCRIPT_DIR/.."
fi

echo "  Copying application files from $REPO_DIR..."
rsync -a --exclude='.git' \
         --exclude='venv' \
         --exclude='*.db' \
         --exclude='backups/' \
         --exclude='downloads/' \
         --exclude='data/' \
         --exclude='.env' \
         --exclude='ao3downloader/' \
         --exclude='__pycache__' \
         "$REPO_DIR/" "$APP_DIR/"

# --- Create Python virtual environment ---

echo "[4/7] Creating Python virtual environment..."
python3 -m venv "$APP_DIR/venv"
"$APP_DIR/venv/bin/pip" install --quiet --upgrade pip
"$APP_DIR/venv/bin/pip" install --quiet -r "$APP_DIR/requirements.txt"

# --- Create directories ---

echo "[5/7] Creating data directories..."
mkdir -p "$APP_DIR/downloads"
mkdir -p "$APP_DIR/backups"
mkdir -p "$APP_DIR/data/recommendations"
mkdir -p "$APP_DIR/certs"
mkdir -p "$APP_DIR/scripts"

# Copy refresh-certs script
cp "$APP_DIR/deploy/refresh-certs.sh" "$APP_DIR/scripts/refresh-certs.sh"
chmod +x "$APP_DIR/scripts/refresh-certs.sh"

# --- Create .env file if it doesn't exist ---

ENV_FILE="$APP_DIR/.env"
if [ ! -f "$ENV_FILE" ]; then
    echo "[6/7] Creating .env file (you must edit this!)..."
    ENCRYPTION_KEY=$("$APP_DIR/venv/bin/python3" -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())")
    cat > "$ENV_FILE" << EOF
# AO3 Tracker Configuration
# REQUIRED: Set your IMAP credentials
AO3TRACKER_EMAIL=your-email@example.com
AO3TRACKER_IMAP_PASSWORD=your-app-specific-password

# Encryption key for stored passwords (auto-generated)
AO3TRACKER_ENCRYPTION_KEY=$ENCRYPTION_KEY
EOF
    chmod 600 "$ENV_FILE"
    echo "  *** IMPORTANT: Edit $ENV_FILE with your IMAP credentials ***"
else
    echo "[6/7] .env file already exists, skipping..."
fi

# --- Fix ownership ---

chown -R "$SERVICE_USER:$SERVICE_USER" "$APP_DIR"

# --- Fetch initial Tailscale certs ---

echo "[7/7] Fetching Tailscale HTTPS certificates..."
bash "$APP_DIR/scripts/refresh-certs.sh"

# --- Install systemd units ---

echo "Installing systemd service..."
cp "$APP_DIR/deploy/ao3-tracker.service" /etc/systemd/system/
cp "$APP_DIR/deploy/ao3-tracker-cert-renewal.service" /etc/systemd/system/
cp "$APP_DIR/deploy/ao3-tracker-cert-renewal.timer" /etc/systemd/system/
systemctl daemon-reload

# --- Print the Tailscale FQDN ---

TS_FQDN=$(tailscale status --json | python3 -c "import sys,json; print(json.load(sys.stdin)['Self']['DNSName'].rstrip('.'))")

echo ""
echo "=== Setup Complete ==="
echo ""
echo "Next steps:"
echo "  1. Edit your credentials:  sudo nano $ENV_FILE"
echo "  2. (Optional) Copy your existing database to: $APP_DIR/ao3_tracker.db"
echo "     then run:  sudo chown $SERVICE_USER:$SERVICE_USER $APP_DIR/ao3_tracker.db"
echo "  3. Start the service:      sudo systemctl enable --now ao3-tracker"
echo "  4. Enable cert renewal:    sudo systemctl enable --now ao3-tracker-cert-renewal.timer"
echo "  5. Access the app at:      https://$TS_FQDN"
echo ""
echo "Useful commands:"
echo "  View logs:    journalctl -u ao3-tracker -f"
echo "  Restart:      sudo systemctl restart ao3-tracker"
echo "  Status:       sudo systemctl status ao3-tracker"
echo ""
