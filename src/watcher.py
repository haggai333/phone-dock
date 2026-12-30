"""Lightweight background call watcher daemon (no Qt dependency)."""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import backend
import notifications

LAUNCHER = str(Path.home() / ".local" / "bin" / "phone-car")


def _send_call_ipc(payload: str) -> bool:
    if not os.path.exists(backend.CALL_SOCK_PATH):
        return False
    try:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(0.5)
        s.connect(backend.CALL_SOCK_PATH)
        s.sendall(payload.encode("utf-8"))
        s.close()
        return True
    except OSError:
        return False


def _spawn_banner(state: str, number: str, name: str) -> None:
    env = os.environ.copy()
    env.setdefault("DISPLAY", ":0")
    env.setdefault("XAUTHORITY", str(Path.home() / ".Xauthority"))
    subprocess.Popen(
        [LAUNCHER, "incoming", state, number, name],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def _desktop_notify(state: str, number: str, name: str) -> None:
    if state != "ringing":
        return
    who = name or number or "Unknown caller"
    body = number if name and number else "Incoming phone call"
    try:
        subprocess.Popen(
            ["notify-send", "-u", "critical", "-t", "10000", f"Incoming Call: {who}", body],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception:
        pass


def _load_bar_colors() -> tuple[str, str]:
    accent, sep_color = "#2e9fff", "#555555"
    try:
        out = subprocess.run(
            ["xrdb", "-query"], capture_output=True, text=True, timeout=1.0
        ).stdout
        for line in out.splitlines():
            if line.startswith("theme.i3.indicator:"):
                accent = line.split(":", 1)[1].strip()
            elif line.startswith("theme.disabled:"):
                sep_color = line.split(":", 1)[1].strip()
    except Exception:
        pass
    return accent, sep_color


def _write_bar_label(phone, call_info: dict, accent: str, sep_color: str) -> None:
    if not phone:
        label = ""
    else:
        name = phone.name.strip()
        if len(name) > 12:
            name = name[:11] + "…"
        cst = call_info.get("state", "idle")
        if cst in ("ringing", "active"):
            who = (call_info.get("name") or call_info.get("number") or "Call").strip()
            if len(who) > 14:
                who = who[:13] + "…"
            color = "#34c759" if cst == "ringing" else "#5ac8fa"
            tag = "Calling" if cst == "ringing" else "In call"
            label = f"%{{F{color}}}\U000f03f2 {tag}: {who}%{{F-}} %{{F{sep_color}}}|%{{F-}}"
        else:
            play = " \U000f0388" if phone.media_status == "playing" else ""
            batt = f" {phone.battery}%" if phone.battery is not None else ""
            label = f"%{{F{accent}}}\U000f011c%{{F-}} {name}{batt}{play} %{{F{sep_color}}}|%{{F-}}"
    try:
        if not backend.BAR_LABEL_FILE.exists() or backend.BAR_LABEL_FILE.read_text() != label:
            backend.BAR_LABEL_FILE.write_text(label)
    except Exception:
        pass


_sync_now = threading.Event()


def _message_loop() -> None:
    """Sync texts when one arrives and every five minutes. Slow, so it has its own thread."""
    while True:
        try:
            _sync_now.clear()
            backend.protect_saved_data()
            phone = backend.active_phone()
            if phone:
                backend.sync_map_messages(phone.address)
                cfg = backend.load_config()
                if cfg.get("keepalive"):
                    backend.keepalive("start")  # comes back after a phone restart
        except Exception as exc:
            print(f"messages: {exc}", file=sys.stderr, flush=True)
        _sync_now.wait(300)


def _notification_loop() -> None:
    """Mirror notifications as they appear."""
    tracker = notifications.Tracker()
    next_link = next_battery = 0.0
    while True:
        wait = 3.0
        try:
            if time.monotonic() >= next_link:
                next_link = time.monotonic() + 30
                backend.keep_wifi_link()
                backend.keep_wifi_audio()
            if time.monotonic() >= next_battery and backend.refresh_battery():
                next_battery = time.monotonic() + 30
            cfg = backend.load_config()
            serial = backend.link_serial()
            got_sms = False
            if cfg.get("mirror_notifications", True) and backend.adb_available(serial):
                items = notifications.fetch(serial)
                fresh = tracker.update(items)
                notifications.save(items)
                muted = set(cfg.get("muted_apps", []))
                for n in fresh[:5]:
                    if n.package not in muted:
                        notifications.popup(n)
                got_sms = any(n.package in notifications.SMS_PACKAGES for n in fresh)
            else:
                wait = 6.0
            if got_sms:
                _sync_now.set()
        except Exception as exc:
            print(f"notifications: {exc}", file=sys.stderr, flush=True)
            wait = 8.0
        time.sleep(wait)


def _reachable_phone():
    """The Bluetooth phone, or a stand-in when it is only reachable over Wi-Fi or hotspot."""
    phone = backend.active_phone()
    if phone or backend.link_mode() == "bluetooth" or not backend.adb_available(backend.link_serial()):
        return phone
    known = backend.list_phones(connected_only=False)
    return backend.PhoneDevice(path="", address="", name=known[0].name if known else "Phone", connected=True,
                               battery=backend.exact_battery(""))


def main() -> int:
    threading.Thread(target=_notification_loop, daemon=True).start()
    threading.Thread(target=_message_loop, daemon=True).start()
    accent, sep_color = _load_bar_colors()
    last_state = "idle"
    last_number = ""
    last_name = ""
    last_seen = 0.0
    while True:
        phone = _reachable_phone()
        if not phone:
            idle_info = {"state": "idle", "number": "", "name": "", "source": "none"}
            _write_bar_label(None, idle_info, accent, sep_color)
            if last_state != "idle":
                _send_call_ipc("close")
                backend.write_call_state_file(idle_info)
                last_state = "idle"
                last_number = ""
                last_name = ""
            time.sleep(3.5)
            continue

        info = backend.get_call_state()
        if info.get("source") != "none":
            last_seen = time.monotonic()
        elif last_state != "idle" and time.monotonic() - last_seen < 12:
            time.sleep(0.5)  # one missed answer on weak Wi-Fi does not mean the call ended
            continue
        st = info.get("state", "idle")
        num = info.get("number", "")
        name = info.get("name", "")
        backend.write_call_state_file(info)
        _write_bar_label(phone, info, accent, sep_color)

        if st != "idle":
            payload = f"update|{st}|{num}|{name}"
            if last_state == "idle":
                # New call just started
                if not _send_call_ipc(payload):
                    _spawn_banner(st, num, name)
                _desktop_notify(st, num, name)
            elif st != last_state or num != last_number or name != last_name:
                if not _send_call_ipc(payload):
                    _spawn_banner(st, num, name)
        elif last_state != "idle":
            _send_call_ipc("close")

        last_state, last_number, last_name = st, num, name
        # Poll faster while a call is active/ringing so hangup updates feel instant
        time.sleep(0.35 if st != "idle" else 1.2)


if __name__ == "__main__":
    raise SystemExit(main())
