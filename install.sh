#!/usr/bin/env bash
# ALOOZ HOSTING - Auto KVM, LXC, Docker & PRoot Supported Deployment Installer
set -uo pipefail

REPO_RAW="${REPO_RAW:-https://raw.githubusercontent.com/skphdplayz/non-kvm-vps-deploy-bot/main}"
APP_DIR="/opt/alooz-bot"
CONF_DIR="/etc/alooz"
CONF="$CONF_DIR/config.json"
DATA_DIR="/var/lib/alooz"
SERVICE="alooz-bot"
UNIT="/etc/systemd/system/$SERVICE.service"
PANEL="/usr/local/bin/alooz"
LOG="/var/log/alooz-bot.log"
PIDFILE="/run/alooz-supervisor.pid"

R=$'\e[1;31m'; G=$'\e[1;32m'; Y=$'\e[1;33m'; C=$'\e[1;36m'; N=$'\e[0m'
say()  { printf '%s\n' "${G}[ALOOZ]${N} $*"; }
warn() { printf '%s\n' "${Y}[WARN]${N} $*"; }
err()  { printf '%s\n' "${R}[ERROR]${N} $*"; }
die()  { err "$*"; exit 1; }
ask()  { local __v; IFS= read -r -p "$2" __v </dev/tty || die "No terminal available for input."; printf -v "$1" '%s' "$__v"; }
pause(){ local _x; ask _x "Press Enter to continue..."; }

banner() {
  clear 2>/dev/null || true
  local colors=(196 208 226 46 51 39 129 201) i=0 line
  while IFS= read -r line; do
    printf '\e[1;38;5;%sm%s\e[0m\n' "${colors[$((i % 8))]}" "$line"
    i=$((i + 1)); sleep 0.07
  done <<'ART'
    _    _      ___   ___  _____
   / \  | |    / _ \ / _ \|__  /
  / _ \ | |   | | | | | | | / /
 / ___ \| |___| |_| | |_| |/ /_
/_/   \_\_____|\___/ \___//____|

 _   _  ___  ____ _____ ___ _   _  ____
| | | |/ _ \/ ___|_   _|_ _| \ | |/ ___|
| |_| | | | \___ \ | |  | ||  \| | |  _
|  _  | |_| |___) || |  | || |\  | |_| |
|_| |_|\___/|____/ |_| |___|_| \_|\____|
ART
  echo
}

has_systemd() { [ -d /run/systemd/system ] && command -v systemctl >/dev/null 2>&1; }

# Auto install Docker, LXC, and KVM packages
install_packages() {
  command -v apt-get >/dev/null 2>&1 || die "This installer supports Ubuntu and Debian hosts (apt-get)."
  say "Installing base system packages and checking runtime environments..."
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq || warn "apt-get update had problems, continuing."
  
  apt-get install -y -qq python3 python3-venv python3-pip curl ca-certificates tar gzip xz-utils \
    util-linux passwd procps iptables bridge-utils >/dev/null || die "Could not install base packages."
  
  apt-get install -y -qq proot >/dev/null 2>&1 || true
  apt-get install -y -qq tmate >/dev/null 2>&1 || true

  # Auto Docker install
  if ! command -v docker >/dev/null 2>&1; then
    say "Installing Docker runtime..."
    apt-get install -y -qq docker.io >/dev/null 2>&1 || warn "Docker installation via apt failed, attempting script install..."
    if ! command -v docker >/dev/null 2>&1; then
      curl -fsSL https://get.docker.com | sh >/dev/null 2>&1 || warn "Docker script installation skipped."
    fi
  fi

  # Auto LXC install
  if ! command -v lxc >/dev/null 2>&1 && ! command -v lxc-create >/dev/null 2>&1; then
    say "Installing LXC runtime..."
    apt-get install -y -qq lxc lxc-templates >/dev/null 2>&1 || warn "LXC installation skipped."
  fi

  # Auto KVM / QEMU install
  if ! command -v qemu-system-x86_64 >/dev/null 2>&1; then
    say "Installing KVM / QEMU virtualization packages..."
    apt-get install -y -qq qemu-kvm libvirt-daemon-system libvirt-clients bridge-utils >/dev/null 2>&1 || warn "KVM installation skipped."
  fi

  local m; m="$(uname -m)"
  if ! command -v proot >/dev/null 2>&1; then
    [ "$m" = x86_64 ] || die "proot is not in your apt repo. Install it manually."
    say "Downloading static proot..."
    curl -fsSL https://proot.gitlab.io/proot/bin/proot -o /usr/local/bin/proot || die "proot download failed."
    chmod 755 /usr/local/bin/proot
  fi

  if ! command -v tmate >/dev/null 2>&1; then
    local a=amd64; [ "$m" = aarch64 ] && a=arm64v8
    local t; t="$(mktemp -d)"
    say "Downloading static tmate..."
    curl -fsSL "https://github.com/tmate-io/tmate/releases/download/2.4.0/tmate-2.4.0-static-linux-$a.tar.xz" \
      | tar -xJ -C "$t" || die "tmate download failed."
    install -m 755 "$t"/*/tmate /usr/local/bin/tmate || die "tmate install failed."
    rm -rf "$t"
  fi
}

fetch() {
  local here; here="$(dirname "${BASH_SOURCE[0]}")"
  if [ "${FORCE_REMOTE:-0}" != 1 ] && [ -f "$here/$1" ] && [ -f "$here/bot.py" ]; then
    cp "$here/$1" "$2"
  else
    curl -fsSL -H 'Cache-Control: no-cache' "$REPO_RAW/$1" -o "$2"
  fi
}

install_code() {
  mkdir -p "$APP_DIR"; chmod 700 "$APP_DIR"
  local tmp; tmp="$(mktemp -d)"
  say "Getting bot code..."
  fetch bot.py "$tmp/bot.py" || die "Could not get bot.py from $REPO_RAW"
  fetch install.sh "$tmp/install.sh" || die "Could not get install.sh from $REPO_RAW"
  python3 -c 'import ast,sys; ast.parse(open(sys.argv[1]).read())' "$tmp/bot.py" || die "bot.py is broken, nothing changed."
  bash -n "$tmp/install.sh" || die "install.sh is broken, nothing changed."
  install -m 600 "$tmp/bot.py" "$APP_DIR/bot.py"
  install -m 755 "$tmp/install.sh" "$PANEL.new" && mv -f "$PANEL.new" "$PANEL"
  rm -rf "$tmp"
  if [ ! -x "$APP_DIR/venv/bin/python" ]; then
    python3 -m venv "$APP_DIR/venv" || die "Could not create Python environment."
  fi
  say "Installing discord.py..."
  "$APP_DIR/venv/bin/pip" install -q --upgrade pip >/dev/null 2>&1 || true
  "$APP_DIR/venv/bin/pip" install -q --upgrade "discord.py>=2.4,<3" || die "pip install failed."
}

setup_config() {
  local token owner code
  while true; do
    ask token "${C}Discord Bot Token: ${N}"
    token="${token//[[:space:]]/}"
    [[ "$token" =~ ^[A-Za-z0-9._-]{50,}$ ]] || { err "That does not look like a bot token."; continue; }
    code="$(printf 'header = "Authorization: Bot %s"\n' "$token" \
      | curl -s -o /dev/null -w '%{http_code}' --max-time 15 -K - https://discord.com/api/v10/users/@me)"
    case "$code" in
      200) say "Token verified."; break ;;
      401) err "Discord rejected this token. Try again." ;;
      *)   warn "Could not verify token (HTTP $code), saving anyway."; break ;;
    esac
  done
  while true; do
    ask owner "${C}Owner Discord ID: ${N}"
    owner="${owner//[[:space:]]/}"
    [[ "$owner" =~ ^[0-9]{17,20}$ ]] && break
    err "Owner ID must be 17-20 digits."
  done
  mkdir -p "$CONF_DIR"; chmod 700 "$CONF_DIR"
  ( umask 077; printf '{"token": "%s", "owner_id": %s}\n' "$token" "$owner" > "$CONF" )
  say "Saved."
}

write_service() {
  if has_systemd; then
    cat > "$UNIT" <<EOF
[Unit]
Description=ALOOZ HOSTING Multi-Engine VPS Bot
After=network-online.target docker.service
Wants=network-online.target

[Service]
ExecStart=$APP_DIR/venv/bin/python -u $APP_DIR/bot.py
Restart=always
RestartSec=5
RestartPreventExitStatus=78
KillMode=process

[Install]
WantedBy=multi-user.target
EOF
    systemctl daemon-reload
    systemctl enable "$SERVICE" >/dev/null 2>&1 || warn "Could not enable autostart."
  else
    warn "No systemd here, using the built-in supervisor."
    cat > "$APP_DIR/run.sh" <<EOF
#!/usr/bin/env bash
echo \$\$ > $PIDFILE
child=
trap 'kill \$child 2>/dev/null; rm -f $PIDFILE; exit 0' TERM INT
while true; do
  $APP_DIR/venv/bin/python -u $APP_DIR/bot.py >> $LOG 2>&1 &
  child=\$!
  wait \$child
  [ \$? -eq 78 ] && break
  sleep 5
done
rm -f $PIDFILE
EOF
    chmod 700 "$APP_DIR/run.sh"
    if command -v crontab >/dev/null 2>&1; then
      { crontab -l 2>/dev/null | grep -v "$APP_DIR/run.sh"; echo "@reboot setsid nohup $APP_DIR/run.sh >/dev/null 2>&1 &"; } | crontab -
    fi
  fi
}

supervisor_pid() {
  local p
  [ -f "$PIDFILE" ] || return 1
  p="$(cat "$PIDFILE")"
  [ -n "$p" ] && grep -qa "$APP_DIR/run.sh" "/proc/$p/cmdline" 2>/dev/null && echo "$p"
}

svc_stop() {
  if has_systemd; then
    systemctl stop "$SERVICE" 2>/dev/null || true
  else
    local p; p="$(supervisor_pid)" && kill "$p" 2>/dev/null
    sleep 1
  fi
}

svc_active() {
  if has_systemd; then systemctl is-active --quiet "$SERVICE"; else supervisor_pid >/dev/null; fi
}

show_log() {
  if has_systemd; then journalctl -u "$SERVICE" -n 15 --no-pager 2>/dev/null; else tail -n 15 "$LOG" 2>/dev/null; fi
}

svc_restart() {
  [ -f "$CONF" ] || { err "No config. Use option 1 first."; return 1; }
  rm -f "$DATA_DIR/status.json"
  if has_systemd; then
    systemctl reset-failed "$SERVICE" 2>/dev/null || true
    systemctl restart "$SERVICE" || { err "Service failed to start."; show_log; return 1; }
  else
    svc_stop
    setsid nohup "$APP_DIR/run.sh" >/dev/null 2>&1 &
  fi
  say "Waiting for the bot to come online..."
  local i
  for i in $(seq 1 45); do
    [ -f "$DATA_DIR/status.json" ] && { say "${G}Bot is ONLINE ✔${N}"; return 0; }
    sleep 1
  done
  err "Bot did not come online. Last log lines:"
  show_log
  return 1
}

run_selftest() {
  say "Testing VPS engine environments (PRoot, Docker, LXC, KVM)..."
  "$APP_DIR/venv/bin/python" "$APP_DIR/bot.py" --selftest \
    || warn "Self test warning: check bot logs for engine details."
}

full_install() {
  install_packages
  install_code
  [ -f "$CONF" ] || setup_config
  write_service
  run_selftest
  banner
  svc_restart
}

do_status() {
  if svc_active; then echo "Service : ${G}running${N}"; else echo "Service : ${R}stopped${N}"; fi
  if svc_active && [ -f "$DATA_DIR/status.json" ]; then
    echo "Discord : ${G}online${N}  $(cat "$DATA_DIR/status.json")"
  else
    echo "Discord : ${R}offline${N}"
  fi
  echo "---- last log lines ----"
  show_log
}

do_resources() {
  echo "${C}CPU cores:${N} $(nproc)    ${C}Load:${N} $(cut -d' ' -f1-3 /proc/loadavg)"
  echo "${C}Memory:${N}"; free -h
  echo "${C}Disk:${N}"; df -h /
  echo "${C}Uptime:${N} $(uptime -p 2>/dev/null || cat /proc/uptime)"
  if [ -f "$DATA_DIR/db.json" ]; then
    echo "${C}VPS list:${N}"
    python3 - "$DATA_DIR/db.json" <<'PY'
import json, sys
vps = json.load(open(sys.argv[1]))["vps"].values()
for v in vps:
    state = "suspended" if v["suspended"] else v["desired"]
    print(f"  #{v['id']} {v['name']} {v['os']} {v['ram']}MB {v['cpu']}CPU {v['disk']}GB {state}")
print(f"  total: {len(vps)}")
PY
    echo "${C}VPS storage:${N} $(du -sh "$DATA_DIR/vps" 2>/dev/null | cut -f1)"
  fi
}

do_reinstall() {
  local a w
  ask a "Reinstall the full system? (y/N): "
  [[ "$a" =~ ^[Yy]$ ]] || return 0
  ask w "Also DELETE all VPS and data? Type DELETE to wipe, or press Enter to keep: "
  svc_stop
  if [ "$w" = DELETE ] && [ -x "$APP_DIR/venv/bin/python" ]; then
    "$APP_DIR/venv/bin/python" "$APP_DIR/bot.py" --cleanup || warn "Cleanup had errors."
    rm -rf "$DATA_DIR"
  fi
  rm -rf "$APP_DIR/venv"
  ( FORCE_REMOTE=1; full_install )
}

do_uninstall() {
  local a
  ask a "This deletes the bot, config and ALL VPS. Type YES to confirm: "
  [ "$a" = YES ] || { say "Cancelled."; return 0; }
  svc_stop
  if [ "$x" = YES ] && [ -x "$APP_DIR/venv/bin/python" ]; then
    "$APP_DIR/venv/bin/python" "$APP_DIR/bot.py" --cleanup \
      || { err "Could not remove all VPS. Uninstall stopped so nothing is left half-deleted."; return 1; }
  fi
  if has_systemd; then
    systemctl disable "$SERVICE" >/dev/null 2>&1 || true
    rm -f "$UNIT"; systemctl daemon-reload
  elif command -v crontab >/dev/null 2>&1; then
    crontab -l 2>/dev/null | grep -v "$APP_DIR/run.sh" | crontab -
  fi
  rm -rf "$APP_DIR" "$CONF_DIR" "$DATA_DIR"
  rm -f "$LOG" "$PIDFILE" "$PANEL"
  say "ALOOZ HOSTING was uninstalled."
  exit 0
}

do_update() {
  say "Updating system..."
  ( FORCE_REMOTE=1; install_packages && install_code && write_service ) || { err "Update failed."; return 1; }
  svc_restart && say "Update complete. Reopen the panel with: alooz"
  exit 0
}

panel() {
  local choice
  while true; do
    banner
    if svc_active; then echo "  Bot: ${G}● running${N}"; else echo "  Bot: ${R}● stopped${N}"; fi
    cat <<EOF

  ${C}========= ALOOZ MANAGEMENT PANEL =========${N}
   1. Reset Owner and Bot Token
   2. Restart Bot
   3. Bot Status
   4. Reinstall Full System
   5. Uninstall Full System
   6. VPS Resource
   7. Update Full System
   0. Exit
  ${C}==========================================${N}
EOF
    ask choice "  Select [0-7]: "
    case "$choice" in
      1) setup_config; svc_restart; pause ;;
      2) svc_restart; pause ;;
      3) do_status; pause ;;
      4) do_reinstall; pause ;;
      5) do_uninstall; pause ;;
      6) do_resources; pause ;;
      7) do_update; pause ;;
      0) say "Bye! Open this panel again with: alooz"; exit 0 ;;
      *) err "Invalid choice."; sleep 1 ;;
    esac
  done
}

main() {
  [ "$(id -u)" -eq 0 ] || die "Run as root (try: sudo -i, then run the command again)."
  if [ "$(basename "$0")" = alooz ]; then
    panel
  else
    banner
    full_install || warn "Fix the problem above, then use the panel."
    pause
    panel
  fi
}

main "$@"; exit