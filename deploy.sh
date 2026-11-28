#!/usr/bin/env bash
# Run on the Mac: push app/ to the Pi and restart. The first run also installs (packages + services).
set -euo pipefail
cd "$(dirname "$0")"
SSH_CFG="../pi/ssh_config"

# .lgd-nfy*: lgpio's live pipes in the app folder on the Pi; excluded so --delete leaves them alone.
rsync -az --delete -e "ssh -F $SSH_CFG" \
  --exclude tests/ --exclude screenshots/ --exclude relay/ --exclude tools/ --exclude .gitignore --exclude __pycache__/ --exclude .pytest_cache/ \
  --exclude .claude/ --exclude pytest.ini --exclude deploy.sh --exclude '.lgd-nfy*' --exclude .DS_Store \
  ./ pi@lyricpi:/home/pi/lyricpi/

ssh -F "$SSH_CFG" lyricpi '
  set -e
  if [ ! -f /etc/systemd/system/lyricpi-kiosk.service ]; then
    sudo bash /home/pi/lyricpi/deploy/install.sh
  else
    sudo systemctl restart lyricpi lyricpi-kiosk
  fi
'
echo "Deployed."
