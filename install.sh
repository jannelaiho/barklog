#!/usr/bin/env bash
# Installs barklog as a service on Raspberry Pi OS / Debian. Safe to run again to update.
#   ./install.sh               install and start the service
#   ./install.sh --no-service  install the command only
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

if [[ $EUID -eq 0 && ${1:-} != --no-service ]]; then
  echo "Run this as your normal user, it asks for sudo when needed." >&2
  exit 1
fi
if [[ $(getconf LONG_BIT) != 64 ]]; then
  echo "barklog needs a 64-bit system: the model runtime has no 32-bit build." >&2
  exit 1
fi

sudo=sudo
[[ $EUID -eq 0 ]] && sudo=
$sudo apt-get update
$sudo apt-get install -y libportaudio2 python3-venv

if ! python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then
  echo "barklog needs Python 3.11 or newer (Raspberry Pi OS Bookworm or later)." >&2
  exit 1
fi

data="$HOME/.local/share/barklog"
config="$HOME/.config/barklog/config.toml"
mkdir -p "$data" "$HOME/.local/bin" "$(dirname "$config")"
python3 -m venv "$data/venv"
"$data/venv/bin/pip" install --quiet --upgrade ".[mqtt]"
ln -sf "$data/venv/bin/barklog" "$HOME/.local/bin/barklog"
if [[ ! -e $config ]]; then
  install -m 600 config.example.toml "$config"  # may hold an MQTT password
fi
"$data/venv/bin/barklog" download-model

if [[ ${1:-} != --no-service ]]; then
  sed -e "s|@USER@|$USER|g" -e "s|@HOME@|$HOME|g" systemd/barklog.service |
    sudo tee /etc/systemd/system/barklog.service >/dev/null
  sudo systemctl daemon-reload
  sudo systemctl enable barklog
  sudo systemctl restart barklog
  echo "Running. Follow it with: journalctl -fu barklog"
fi
echo "Settings: $config"
echo "Microphones:"
"$data/venv/bin/barklog" devices || true
