#!/usr/bin/env bash
# Refresh Tailscale HTTPS certificates
# Called by systemd as ExecStartPre and by the cert renewal timer

set -euo pipefail

CERT_DIR="/opt/ao3-tracker/certs"
mkdir -p "$CERT_DIR"

# Get the Tailscale FQDN for this machine
TS_FQDN=$(tailscale status --json | python3 -c "import sys,json; print(json.load(sys.stdin)['Self']['DNSName'].rstrip('.'))")

if [ -z "$TS_FQDN" ]; then
    echo "ERROR: Could not determine Tailscale FQDN. Is Tailscale running?"
    exit 1
fi

echo "Fetching Tailscale certs for: $TS_FQDN"
tailscale cert --cert-file "$CERT_DIR/cert.pem" --key-file "$CERT_DIR/key.pem" "$TS_FQDN"

# Fix permissions
chown ao3tracker:ao3tracker "$CERT_DIR/cert.pem" "$CERT_DIR/key.pem"
chmod 600 "$CERT_DIR/key.pem"
chmod 644 "$CERT_DIR/cert.pem"

echo "Certs refreshed successfully for $TS_FQDN"
