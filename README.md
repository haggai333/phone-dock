# Phone Dock (working name)

Use an Android phone from a Linux desktop: calls, texts, contacts, notifications, music, screen mirroring and hotspot.

## Install
1. Pair the phone over Bluetooth and turn on Bluetooth tethering.
2. Turn on USB debugging, plug in once, and accept the prompt.
3. Run `./install.sh`, then `phone-car open`.

## How it works
| Feature | Uses |
|---|---|
| Contacts, call history, texts, music | Standard Bluetooth |
| Answer, hang up, dial, notifications, mirroring, Wi-Fi audio, hotspot | Android debugging (adb) over Bluetooth tethering |

`phone/tether.jar` is built from `phone/java` with `phone/build.sh`. It turns tethering on through adb without unlocking the phone.
Notifications are held in memory only. Synced texts, contacts and calls are stored encrypted in `~/.cache/phone-car`; the key is in your login keyring.

Connect by Bluetooth, the Wi-Fi both devices share, or the phone's hotspot. Colours and font follow the desktop theme.

## Known limits
- After a phone restart, plug in USB once: Android turns wireless debugging off.
- "Keep Bluetooth and tethering on" runs on the phone until it restarts, and turns Bluetooth back on even if you switch it off.
- The hotspot uses mobile data and the band set on the phone (2.4 GHz or 5 GHz).
- Same Wi-Fi uses Android's encrypted Wireless debugging. The phone asks once per Wi-Fi access point; tick "Always allow" and tap Allow.
- While adb-over-network is on, only computers approved on the phone can connect. Avoid untrusted Wi-Fi.
- Tested on one phone only: moto e14, Android 14.

## Before this can be sold
- Replace adb with a phone app (notification access, call control). Ordinary buyers will not enable debugging.
- First-run setup screen, .deb/Flatpak package, updates, tests on several phones and desktops.
- Choose a licence: PyQt6 is GPL or paid. PySide6 (LGPL) is the usual way round this.
- Final name and icon, privacy policy. Do not use "CarPlay": it is Apple's trademark.

Tests: `python3 tests/test_core.py`
