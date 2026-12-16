#!/usr/bin/env bash
set -Eeuo pipefail

RAW="https://raw.githubusercontent.com/skphdplayz/non-kvm-vps-deploy-bot/main"
APP_DIR="$HOME/alooz-vps-deploy-bot"
SERVICE="alooz-vps-bot.service"
UNIT_DIR="$HOME/.config/systemd/user"
UNIT="$UNIT_DIR/$SERVICE"

banner() {
  clear 2>/dev/null || true
  printf '\033[1;36m'
  cat <<'BANNER'
    _    _     ___   ___  ______
   / \  | |   / _ \ / _ \|__  /
  / _ \ | |  | | | | | | | / /
 / ___ \| |__| |_| | |_| |/ /_
/_/   \_\_____\___/ \___//____|
          ALOOZ HOSTING
       VPS DEPLOY BOT INSTALLER
BANNER
  printf '\033[0m\n'
}
fail(){ echo "ERROR: $*" >&2; exit 1; }

manage() {
  while true; do
    banner
    echo "========== TERMINAL MANAGEMENT PANEL =========="
    echo "1. Reset Bot Token & Owner ID"
    echo "2. Bot status"
    echo "3. VPS Resources"
    echo "4. Reinstall bot system"
    echo "5. Restart Bot"
    echo "6. Uninstall bot system"
    echo "7. Update bot"
    echo "8. Exit"
    echo "================================================"
    read -r -p "Choose [1-8]: " choice
    case "$choice" in
      1)
        read -r -p "New Discord Bot Token: " token
        read -r -p "New Owner Discord ID: " owner
        [[ -n "$token" ]] || { echo "Token cannot be empty."; sleep 2; continue; }
        [[ "$owner" =~ ^[0-9]{15,25}$ ]] || { echo "Invalid Owner ID."; sleep 2; continue; }
        umask 077
        cat > "$APP_DIR/.env" <<EOF
DISCORD_TOKEN=$token
OWNER_ID=$owner
PREFIX=!
EOF
        chmod 600 "$APP_DIR/.env"
        systemctl --user restart "$SERVICE" 2>/dev/null || { pkill -f "$APP_DIR/bot.js" || true; nohup node "$APP_DIR/bot.js" > "$APP_DIR/bot.log" 2>&1 & }
        echo "Credentials updated."; read -r -p "Press Enter..."
        ;;
      2)
        if command -v systemctl >/dev/null && systemctl --user show-environment >/dev/null 2>&1; then
          systemctl --user status "$SERVICE" --no-pager || true
        elif [[ -f "$APP_DIR/bot.pid" ]] && kill -0 "$(cat "$APP_DIR/bot.pid")" 2>/dev/null; then
          echo "Bot process is running (PID $(cat "$APP_DIR/bot.pid"))."
        else
          echo "Bot process is not running."
        fi
        read -r -p "Press Enter..."
        ;;
      3)
        echo "--- CPU ---"; (command -v lscpu >/dev/null && lscpu | head -n 12) || echo "CPU info unavailable"
        echo "--- MEMORY ---"; (command -v free >/dev/null && free -h) || echo "RAM info unavailable"
        echo "--- DISK ---"; (command -v df >/dev/null && df -h) || echo "Disk info unavailable"
        echo "--- UPTIME ---"; (command -v uptime >/dev/null && uptime) || true
        read -r -p "Press Enter..."
        ;;
      4)
        cd "$APP_DIR"
        npm install --omit=dev
        node --check bot.js
        systemctl --user restart "$SERVICE" 2>/dev/null || { pkill -f "$APP_DIR/bot.js" || true; nohup node "$APP_DIR/bot.js" > "$APP_DIR/bot.log" 2>&1 & }
        echo "Bot application reinstalled/restarted. VPS operating system was not changed."
        read -r -p "Press Enter..."
        ;;
      5)
        systemctl --user restart "$SERVICE" 2>/dev/null || { pkill -f "$APP_DIR/bot.js" || true; nohup node "$APP_DIR/bot.js" > "$APP_DIR/bot.log" 2>&1 & }
        echo "Restart requested."; sleep 2
        ;;
      6)
        read -r -p "Type DELETE-BOT to confirm bot removal: " confirm
        if [[ "$confirm" == "DELETE-BOT" ]]; then
          systemctl --user disable --now "$SERVICE" 2>/dev/null || true
          rm -f "$UNIT"
          systemctl --user daemon-reload 2>/dev/null || true
          pkill -f "$APP_DIR/bot.js" 2>/dev/null || true
          rm -rf "$APP_DIR"
          echo "ALOOZ bot files and service removed. VPS operating system and other data were left untouched."
          exit 0
        fi
        echo "Cancelled."; sleep 2
        ;;
      7)
        cd "$APP_DIR"
        git pull --ff-only 2>/dev/null || curl -fsSL "$RAW/bot.js" -o bot.js
        node --check bot.js
        npm install --omit=dev
        systemctl --user restart "$SERVICE" 2>/dev/null || true
        echo "Update completed."; read -r -p "Press Enter..."
        ;;
      8) exit 0 ;;
      *) echo "Invalid option."; sleep 1 ;;
    esac
  done
}

banner
if [[ -f "$APP_DIR/.env" && -f "$APP_DIR/bot.js" ]]; then
  manage
fi

command -v bash >/dev/null || fail "Bash is required."
command -v curl >/dev/null || fail "curl is required."
echo "Linux user-space Discord bot installer"
echo "No KVM, LXC, Docker or QEMU dependency."
echo "Node.js 20+ and outbound Discord access are required."
echo

read -r -p "Discord Bot Token: " BOT_TOKEN
read -r -p "Discord Owner User ID: " OWNER_ID
[[ -n "$BOT_TOKEN" ]] || fail "Bot token cannot be empty."
[[ "$OWNER_ID" =~ ^[0-9]{15,25}$ ]] || fail "Owner ID must be a Discord numeric user ID."

mkdir -p "$APP_DIR"
cd "$APP_DIR"

if ! command -v node >/dev/null 2>&1 || ! node -e 'process.exit(Number(process.versions.node.split(".")[0])>=20?0:1)'; then
  if command -v apt-get >/dev/null 2>&1; then
    if command -v sudo >/dev/null 2>&1; then
      sudo apt-get update
      sudo apt-get install -y nodejs npm curl
    elif [[ "$(id -u)" -eq 0 ]]; then
      apt-get update
      apt-get install -y nodejs npm curl
    else
      fail "Install Node.js 20+ with your VPS provider, then rerun."
    fi
  else
    fail "Install Node.js 20+ manually on this Linux distribution."
  fi
fi

NODE_MAJOR="$(node -p 'Number(process.versions.node.split(".")[0])')"
[[ "$NODE_MAJOR" -ge 20 ]] || fail "Node.js 20+ required; detected $(node -v)."

echo "Downloading bot source from GitHub..."
curl -fsSL "$RAW/bot.js" -o bot.js || fail "Could not download bot.js. Upload both files to the repository main branch."
umask 077
cat > .env <<EOF
DISCORD_TOKEN=$BOT_TOKEN
OWNER_ID=$OWNER_ID
PREFIX=!
EOF
chmod 600 .env
npm init -y >/dev/null 2>&1
npm install --omit=dev discord.js dotenv
node --check bot.js || fail "JavaScript syntax check failed."

if command -v systemctl >/dev/null 2>&1 && systemctl --user show-environment >/dev/null 2>&1; then
  mkdir -p "$UNIT_DIR"
  cat > "$UNIT" <<EOF
[Unit]
Description=ALOOZ HOSTING VPS Deploy Discord Bot
After=network-online.target
Wants=network-online.target
[Service]
Type=simple
WorkingDirectory=$APP_DIR
ExecStart=$(command -v node) $APP_DIR/bot.js
Restart=always
RestartSec=5
Environment=NODE_ENV=production
[Install]
WantedBy=default.target
EOF
  systemctl --user daemon-reload
  systemctl --user enable --now "$SERVICE"
  echo "Systemd user service enabled."
  echo "For reboot persistence, if permitted: sudo loginctl enable-linger $USER"
else
  echo "Systemd user service unavailable; using nohup fallback."
  nohup node "$APP_DIR/bot.js" > "$APP_DIR/bot.log" 2>&1 &
  echo "$!" > "$APP_DIR/bot.pid"
fi

echo
echo "ALOOZ HOSTING BOT INSTALLED."
echo "Run terminal management panel: bash $APP_DIR/install.sh"
echo "Bot logs: journalctl --user -u $SERVICE -f"
echo "Remember: invite the bot with applications.commands and bot scopes."
echo
read -r -p "Open terminal management panel now? [Y/n]: " open_panel
if [[ ! "$open_panel" =~ ^[Nn]$ ]]; then manage; fi
