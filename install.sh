#!/usr/bin/env bash
# Install or update Phone Dock for the current user. Re-run any time.
set -euo pipefail
cd "$(dirname "$0")"
need=(); for c in python3 adb bluetoothctl nmcli notify-send; do command -v $c >/dev/null || need+=("$c"); done
python3 -c 'import PyQt6, dbus' 2>/dev/null || need+=("python3-pyqt6 python3-dbus")
python3 -c 'import cryptography, secretstorage' 2>/dev/null || need+=("python3-cryptography python3-secretstorage")
[ ${#need[@]} = 0 ] || { echo "Missing: ${need[*]}"; exit 1; }
APP="$HOME/.local/share/phone-car"; BIN="$HOME/.local/bin"; UNITS="$HOME/.config/systemd/user"; CONF="$HOME/.config/phone-car"
mkdir -p "$APP/phone" "$BIN" "$UNITS" "$HOME/.local/share/applications"; mkdir -p -m 700 "$CONF"; chmod 700 "$CONF"
install -m 644 src/*.py "$APP/"; install -m 644 phone/tether.jar phone/keepalive.sh "$APP/phone/"
install -m 755 bin/* "$BIN/"; install -m 644 systemd/*.service "$UNITS/"
sed "s|^Exec=phone-car|Exec=$BIN/phone-car|" phone-car.desktop > "$HOME/.local/share/applications/phone-car.desktop"
if [ ! -f "$CONF/link.conf" ]; then
  MAC=$(bluetoothctl devices Paired | awk '{print $2}' | while read -r m; do bluetoothctl info "$m" | grep -q 'Icon: phone' && { echo "$m"; break; }; done)
  [ -n "$MAC" ] || { echo "Pair your phone over Bluetooth first, then run this again."; exit 1; }
  USB=$(adb devices | awk '$2=="device" && $1 !~ /:/ {print $1; exit}')
  printf 'MAC="%s"\nUSB_SERIAL="%s"\n' "$MAC" "${USB:-none}" > "$CONF/link.conf"
fi
[ -f "$CONF/config.json" ] || echo '{"allow_adb_calls": true, "adb_serial": "192.168.44.1:5555"}' > "$CONF/config.json"
chmod 600 "$CONF"/*
systemctl --user daemon-reload
systemctl --user enable -q phone-bt-watch phone-car-watch
systemctl --user restart phone-bt-watch phone-car-watch
echo "Installed. Open it with: phone-car open"
