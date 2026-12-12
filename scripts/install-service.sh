#!/usr/bin/env bash
# Install (or remove) the mchost web dashboard as a systemd user service.
#
# Run this ON the machine that hosts the servers (the service must live where
# the instance data lives). It installs ~/.config/systemd/user/mchost.service,
# enables lingering so the dashboard survives logouts and reboots, and starts
# the service. The containers keep their own `restart: unless-stopped`
# policy, so the game servers come back with the user manager as well.
#
# Usage:
#   scripts/install-service.sh [--host HOST] [--port PORT] [--remove] [--print]
#
#   --host   bind address (default 0.0.0.0, reachable over Tailscale/LAN)
#   --port   listen port   (default 8800)
#   --remove disable and delete the service
#   --print  print the unit file instead of installing it
set -euo pipefail

ROOT="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.." && pwd)"
SERVICE_NAME="mchost.service"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
UNIT_FILE="$UNIT_DIR/$SERVICE_NAME"

HOST="0.0.0.0"
PORT="8800"
REMOVE=0
PRINT=0

usage() {
    sed -n '2,20p' "$(readlink -f "${BASH_SOURCE[0]}")" | sed 's/^# \{0,1\}//'
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --host) HOST="$2"; shift 2 ;;
        --port) PORT="$2"; shift 2 ;;
        --remove) REMOVE=1; shift ;;
        --print) PRINT=1; shift ;;
        -h|--help) usage; exit 0 ;;
        *) echo "unknown option: $1" >&2; exit 1 ;;
    esac
done

render_unit() {
    cat <<EOF
[Unit]
Description=mchost dashboard (containerized Minecraft hosting)
After=network-online.target
Wants=network-online.target

[Service]
WorkingDirectory=$ROOT
ExecStart=$ROOT/.venv/bin/mchost web --host $HOST --port $PORT
Restart=on-failure
RestartSec=3

[Install]
WantedBy=default.target
EOF
}

if [[ $PRINT -eq 1 ]]; then
    render_unit
    exit 0
fi

if [[ $REMOVE -eq 1 ]]; then
    if systemctl --user is-enabled "$SERVICE_NAME" >/dev/null 2>&1; then
        systemctl --user disable --now "$SERVICE_NAME"
    fi
    if [[ -f "$UNIT_FILE" ]]; then
        rm -f "$UNIT_FILE"
        systemctl --user daemon-reload
        echo "Removed $UNIT_FILE"
    else
        echo "No $UNIT_FILE found."
    fi
    echo "Note: lingering is still enabled; turn it off with:"
    echo "  loginctl disable-linger \$USER"
    exit 0
fi

# The venv binary is used directly so the service never needs uv on PATH.
BIN="$ROOT/.venv/bin/mchost"
if [[ ! -x "$BIN" ]]; then
    echo "No .venv yet; running uv sync..."
    (cd "$ROOT" && uv sync)
fi
if [[ ! -x "$BIN" ]]; then
    echo "error: $BIN is still missing after uv sync." >&2
    exit 1
fi

loopback() {
    case "$1" in
        127.*|localhost|::1) return 0 ;;
        *) return 1 ;;
    esac
}

if ! loopback "$HOST"; then
    # Reproduce mchost's own guard: a network bind needs a dashboard password.
    password_set="$(cd "$ROOT" && .venv/bin/python -c "
from mchost.paths import find_root, Layout
from mchost.web import auth
print('yes' if auth.has_password(Layout(find_root())) else 'no')
")"
    if [[ "$password_set" != "yes" ]]; then
        echo "Binding $HOST exposes the dashboard beyond localhost, and no"
        echo "dashboard password is set yet."
        read -r -p "Set one now? [Y/n] " answer
        if [[ ! "${answer:-y}" =~ ^[Yy] ]]; then
            echo "Falling back to a localhost-only bind (use an SSH tunnel to reach it)."
            HOST="127.0.0.1"
        else
            "$BIN" passwd
        fi
    fi
fi

mkdir -p "$UNIT_DIR"
render_unit > "$UNIT_FILE"
chmod 600 "$UNIT_FILE"

# Lingering keeps the user manager (and therefore the dashboard and its
# containers) running after logout and across reboots.
loginctl enable-linger "$USER" 2>/dev/null || true
systemctl --user daemon-reload
systemctl --user enable --now "$SERVICE_NAME"

sleep 1
if systemctl --user is-active --quiet "$SERVICE_NAME"; then
    echo
    echo "mchost is running as a user service."
    if loopback "$HOST"; then
        echo "URL: http://127.0.0.1:$PORT (from this machine; tunnel for remote use)"
    else
        echo "URL: http://127.0.0.1:$PORT (locally) — or http://<this-machine-ip>:$PORT"
    fi
    echo "Logs:   journalctl --user -u $SERVICE_NAME -f"
    echo "Status: systemctl --user status $SERVICE_NAME"
else
    echo "The service was installed but did not come up; check:"
    systemctl --user status "$SERVICE_NAME" --no-pager || true
    exit 1
fi
