#!/usr/bin/env bash
# Run ON the Pi, from the synced app folder:  sudo /home/pi/lyricpi/deploy/install.sh
# Safe to re-run: packages, units and config converge to the same state.
set -euo pipefail

[[ $EUID -eq 0 ]] || { echo "Run with sudo." >&2; exit 1; }
APP_USER=pi
APP_HOME=/home/$APP_USER
HERE="$(cd "$(dirname "$0")" && pwd)"

echo "1/4 Packages"
apt-get update
# fonts-noto-*: lyrics in scripts the two vendored fonts don't cover (accents are covered; CJK, Cyrillic... are not).
apt-get install -y --no-install-recommends \
  cage chromium \
  python3-aiohttp python3-gpiozero python3-lgpio \
  fonts-dejavu-core fonts-noto-core fonts-noto-cjk

echo "2/4 Config"
CONF_DIR=$APP_HOME/.config/lyricpi
install -d -o $APP_USER -g $APP_USER -m 700 "$CONF_DIR"
if [[ ! -f $CONF_DIR/config.env ]]; then
  install -o $APP_USER -g $APP_USER -m 600 /dev/null "$CONF_DIR/config.env"
  cat > "$CONF_DIR/config.env" <<'EOF'
# Desk Lyric Player settings. Restart after editing: sudo systemctl restart lyricpi lyricpi-kiosk
# Spotify: nothing to set here. The screen shows a QR code; scan it with a phone on the same Wi-Fi.
# 90 or -90 turns the 1560x720 page onto the portrait panel; 0 for a normal landscape screen.
ROTATION=-90
# Positive = lyric lines light up later, negative = earlier (milliseconds).
LYRIC_OFFSET_MS=0
EOF
fi
chmod +x "$HERE/wait-for-backend.sh"

echo "3/4 Services"
install -m 644 "$HERE/lyricpi.service" /etc/systemd/system/lyricpi.service
install -m 644 "$HERE/lyricpi-kiosk.service" /etc/systemd/system/lyricpi-kiosk.service
systemctl daemon-reload
systemctl set-default graphical.target
systemctl enable lyricpi.service lyricpi-kiosk.service

echo "4/4 Starting"
systemctl restart lyricpi.service lyricpi-kiosk.service
systemctl --no-pager --lines=0 status lyricpi.service lyricpi-kiosk.service || true
