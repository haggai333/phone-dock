"""Standard Bluetooth backend (BlueZ, AVRCP, OBEX PBAP/MAP, optional oFono/ADB call bridge)."""
from __future__ import annotations

import json
import os
import re
import socket
import struct
import subprocess
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

import vault
from vcards import (
    CallEntry,
    Contact,
    build_bmessage,
    parse_bmessage_body,
    parse_calls,
    parse_contacts,
)

CACHE_DIR = Path.home() / ".cache" / "phone-car"
CONFIG_FILE = Path.home() / ".config" / "phone-car" / "config.json"
SOCK_PATH = f"/run/user/{os.getuid()}/phone-car.sock"
CALL_SOCK_PATH = f"/run/user/{os.getuid()}/phone-car-call.sock"
CALL_STATE_FILE = Path(f"/run/user/{os.getuid()}/phone-car-call.json")
HOTSPOT_STATE_FILE = Path(f"/run/user/{os.getuid()}/phone-car-hotspot.json")
LINK_STATE_FILE = Path(f"/run/user/{os.getuid()}/phone-car-link.json")
WIFI_LINK_FILE = CACHE_DIR / "phone-wifi-link"
CONTACTS_FILE = CACHE_DIR / "contacts.enc"
CALLS_FILE = CACHE_DIR / "calls.enc"
MESSAGES_FILE = CACHE_DIR / "messages.enc"
BATTERY_FILE = Path(f"/run/user/{os.getuid()}/phone-car-battery.json")
BAR_LABEL_FILE = Path(f"/run/user/{os.getuid()}/phone-car-bar.txt")

_adb_cache: tuple[float, str] = (0.0, "")

PHONE_UUIDS = {
    "0000111f-0000-1000-8000-00805f9b34fb",  # Handsfree Audio Gateway
    "0000112f-0000-1000-8000-00805f9b34fb",  # PBAP Server
    "00001132-0000-1000-8000-00805f9b34fb",  # MAP Server
}

PROFILE_LABELS = {
    "0000110a-0000-1000-8000-00805f9b34fb": "A2DP",
    "0000110e-0000-1000-8000-00805f9b34fb": "AVRCP",
    "0000111f-0000-1000-8000-00805f9b34fb": "HFP",
    "0000112f-0000-1000-8000-00805f9b34fb": "PBAP",
    "00001132-0000-1000-8000-00805f9b34fb": "MAP",
    "00001116-0000-1000-8000-00805f9b34fb": "PAN",
}


@dataclass
class PhoneDevice:
    path: str
    address: str
    name: str
    connected: bool
    battery: int | None = None
    icon: str = ""
    profiles: list[str] = field(default_factory=list)
    media_connected: bool = False
    media_player_path: str = ""
    media_status: str = "stopped"
    track_title: str = ""
    track_artist: str = ""
    track_album: str = ""
    track_duration_ms: int = 0
    track_position_ms: int = 0
    pan_connected: bool = False


@dataclass
class SmsMessage:
    handle: str
    folder: str
    sender: str
    sender_name: str
    subject: str
    body: str
    timestamp: str
    read: bool = True


def load_config() -> dict:
    try:
        return json.loads(CONFIG_FILE.read_text())
    except Exception:
        return {"allow_adb_calls": False, "adb_serial": "192.168.44.1:5555"}


def save_config(cfg: dict) -> None:
    CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_FILE.write_text(json.dumps(cfg, indent=2))


def _ensure_cache() -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(CACHE_DIR, 0o700)


def protect_saved_data() -> None:
    """Encrypt anything an older version left readable."""
    for name, target in (("contacts.vcf", CONTACTS_FILE), ("calls.vcf", CALLS_FILE), ("messages.json", MESSAGES_FILE)):
        vault.absorb(CACHE_DIR / name, target)


class _ObexLock:
    """One OBEX session at a time, across the dashboard and the watcher."""

    def __enter__(self):
        import fcntl
        self._f = open(f"/run/user/{os.getuid()}/phone-car-obex.lock", "w")
        fcntl.flock(self._f, fcntl.LOCK_EX)

    def __exit__(self, *_a):
        self._f.close()


def _locked(fn):
    import functools

    @functools.wraps(fn)
    def inner(*a, **k):
        with _ObexLock():
            return fn(*a, **k)
    return inner


def _dbus_mod():
    import dbus

    return dbus


def _get_managed_objects(sys_bus):
    dbus = _dbus_mod()
    om = dbus.Interface(
        sys_bus.get_object("org.bluez", "/"), "org.freedesktop.DBus.ObjectManager"
    )
    return om.GetManagedObjects()


def _is_phone_props(props: dict) -> bool:
    icon = str(props.get("Icon", "")).lower()
    if icon == "phone":
        return True
    uuids = {str(u).lower() for u in props.get("UUIDs", [])}
    return bool(uuids & PHONE_UUIDS)


def parse_battery(text: str) -> int | None:
    """Exact level from `dumpsys battery`."""
    level = re.search(r"^\s*level:\s*(\d+)", text, re.M)
    scale = re.search(r"^\s*scale:\s*(\d+)", text, re.M)
    if not level:
        return None
    pct = round(int(level[1]) * 100 / (int(scale[1]) if scale and int(scale[1]) else 100))
    return pct if 0 <= pct <= 100 else None


def refresh_battery() -> bool:
    """Save the phone's exact level. Bluetooth itself only reports steps of about 20%."""
    serial = link_serial()
    if not adb_available(serial):
        return False
    connected = list_phones(connected_only=True)
    if len(connected) > 1:
        return False  # cannot tell which phone the link belongs to
    try:
        pct = parse_battery(_adb(serial, "shell", "dumpsys", "battery", timeout=5).stdout)
    except Exception:
        return False
    if pct is None:
        return False
    tmp = BATTERY_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps({"address": connected[0].address if connected else "", "level": pct, "time": time.time()}))
    tmp.replace(BATTERY_FILE)
    return True


def exact_battery(address: str) -> int | None:
    """The saved exact level for this phone, unless it is too old to trust."""
    try:
        d = json.loads(BATTERY_FILE.read_text())
        return d["level"] if d["address"] == address and 0 <= time.time() - d["time"] < 180 else None
    except Exception:
        return None


def list_phones(connected_only: bool = False) -> list[PhoneDevice]:
    """Enumerate paired (or connected) Bluetooth phones from BlueZ."""
    try:
        dbus = _dbus_mod()
        bus = dbus.SystemBus()
        objs = _get_managed_objects(bus)
    except Exception:
        return []

    players: dict[str, tuple[str, dict]] = {}
    for path, ifaces in objs.items():
        if "org.bluez.MediaPlayer1" in ifaces:
            mp = ifaces["org.bluez.MediaPlayer1"]
            dev_path = str(mp.get("Device", ""))
            if dev_path:
                players[dev_path] = (str(path), mp)

    phones: list[PhoneDevice] = []
    for path, ifaces in objs.items():
        if "org.bluez.Device1" not in ifaces:
            continue
        dev = ifaces["org.bluez.Device1"]
        if not _is_phone_props(dev):
            continue
        connected = bool(dev.get("Connected", False))
        if connected_only and not connected:
            continue
        uuids = {str(u).lower() for u in dev.get("UUIDs", [])}
        profiles = [label for uid, label in PROFILE_LABELS.items() if uid in uuids]
        batt_val = None
        if "org.bluez.Battery1" in ifaces:
            try:
                batt_val = int(ifaces["org.bluez.Battery1"]["Percentage"])
            except Exception:
                batt_val = None
        if connected:
            exact = exact_battery(str(dev.get("Address", "")))
            batt_val = batt_val if exact is None else exact

        mc = ifaces.get("org.bluez.MediaControl1", {})
        net = ifaces.get("org.bluez.Network1", {})
        player_path = ""
        media_status = "stopped"
        title = artist = album = ""
        dur = pos = 0
        if str(path) in players:
            player_path, mp = players[str(path)]
            media_status = str(mp.get("Status", "stopped")).lower()
            pos = int(mp.get("Position", 0) or 0)
            track = mp.get("Track", {}) or {}
            title = str(track.get("Title", "") or "")
            if title == "Not Provided":
                title = ""
            artist = str(track.get("Artist", "") or "")
            album = str(track.get("Album", "") or "")
            dur = int(track.get("Duration", 0) or 0)

        phones.append(
            PhoneDevice(
                path=str(path),
                address=str(dev.get("Address", "")),
                name=str(dev.get("Alias") or dev.get("Name") or "Phone"),
                connected=connected,
                battery=batt_val,
                icon=str(dev.get("Icon", "")),
                profiles=profiles,
                media_connected=bool(mc.get("Connected", False)),
                media_player_path=player_path,
                media_status=media_status,
                track_title=title,
                track_artist=artist,
                track_album=album,
                track_duration_ms=dur,
                track_position_ms=pos,
                pan_connected=bool(net.get("Connected", False)),
            )
        )
    phones.sort(key=lambda d: (not d.connected, d.name.lower()))
    return phones


def active_phone() -> PhoneDevice | None:
    phones = list_phones(connected_only=True)
    return phones[0] if phones else None


def media_action(action: str, device_path: str | None = None) -> tuple[bool, str]:
    """Send AVRCP control (play, pause, playpause, next, previous, stop)."""
    try:
        dbus = _dbus_mod()
        bus = dbus.SystemBus()
        phone = None
        if device_path:
            for p in list_phones(connected_only=True):
                if p.path == device_path:
                    phone = p
                    break
        else:
            phone = active_phone()
        if not phone:
            return False, "No phone connected"
        if not phone.media_player_path:
            return False, "No active AVRCP media player"
        mp = dbus.Interface(
            bus.get_object("org.bluez", phone.media_player_path),
            "org.bluez.MediaPlayer1",
        )
        act = action.lower()
        if act == "playpause":
            if phone.media_status == "playing":
                mp.Pause()
            else:
                mp.Play()
        elif act == "play":
            mp.Play()
        elif act == "pause":
            mp.Pause()
        elif act == "next":
            mp.Next()
        elif act == "previous":
            mp.Previous()
        elif act == "stop":
            mp.Stop()
        else:
            return False, f"Unknown media action: {action}"
        return True, "ok"
    except Exception as exc:
        return False, str(exc)


def device_connect(device_path: str, connect: bool = True) -> tuple[bool, str]:
    try:
        dbus = _dbus_mod()
        bus = dbus.SystemBus()
        dev = dbus.Interface(
            bus.get_object("org.bluez", device_path), "org.bluez.Device1"
        )
        if connect:
            dev.Connect(timeout=12)
        else:
            dev.Disconnect(timeout=6)
        return True, "Connected" if connect else "Disconnected"
    except Exception as exc:
        return False, str(exc)


def reconnect_audio_profile(device_path: str) -> tuple[bool, str]:
    """Reconnect A2DP Audio Source profile (0000110a) on the phone."""
    try:
        dbus = _dbus_mod()
        bus = dbus.SystemBus()
        dev = dbus.Interface(
            bus.get_object("org.bluez", device_path), "org.bluez.Device1"
        )
        dev.ConnectProfile("0000110a-0000-1000-8000-00805f9b34fb", timeout=10)
        return True, "Audio profile connected"
    except Exception as exc:
        return False, str(exc)


def get_volume() -> int:
    """Return default sink volume clamped 0..100."""
    try:
        out = subprocess.run(
            ["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"],
            capture_output=True,
            text=True,
            timeout=1.5,
        ).stdout
        m = re.search(r"Volume:\s*([0-9.]+)", out)
        if m:
            return max(0, min(100, int(round(float(m.group(1)) * 100))))
    except Exception:
        pass
    return 40


def set_volume(pct: int) -> None:
    """Set default sink volume safely clamped 0..100%."""
    clamped = max(0, min(100, int(pct)))
    try:
        subprocess.run(
            ["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", f"{clamped / 100.0:.2f}"],
            capture_output=True,
            timeout=1.5,
        )
    except Exception:
        pass


def _wait_obex_transfer(bus, tr_path: str, out_file: Path, timeout_s: float = 20.0) -> bool:
    dbus = _dbus_mod()
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            tp = dbus.Interface(
                bus.get_object("org.bluez.obex", tr_path),
                "org.freedesktop.DBus.Properties",
            )
            st = str(tp.Get("org.bluez.obex.Transfer1", "Status"))
            if st == "complete":
                return True
            if st == "error":
                return False
        except Exception:
            if out_file.exists() and out_file.stat().st_size > 0:
                return True
            return False
        time.sleep(0.12)
    return out_file.exists() and out_file.stat().st_size > 0


@_locked
def sync_pbap(
    address: str,
    kind: str = "pb",
    max_count: int = 300,
    timeout_s: float = 18.0,
) -> tuple[bool, str, str]:
    """Pull vCard data ('pb' contacts or 'cch' call history) over standard OBEX PBAP."""
    _ensure_cache()
    cache_file = CONTACTS_FILE if kind == "pb" else CALLS_FILE
    tmp_file = vault.RUNTIME / f"phone-car-{kind}.tmp.vcf"
    if tmp_file.exists():
        tmp_file.unlink()
    sess = None
    client = None
    try:
        dbus = _dbus_mod()
        bus = dbus.SessionBus()
        client = dbus.Interface(
            bus.get_object("org.bluez.obex", "/org/bluez/obex"),
            "org.bluez.obex.Client1",
        )
        sess = client.CreateSession(address, {"Target": "pbap"}, timeout=8)
        pb = dbus.Interface(
            bus.get_object("org.bluez.obex", sess),
            "org.bluez.obex.PhonebookAccess1",
        )
        pb.Select("int", kind, timeout=8)
        opts = {"Format": "vcard30"}
        if max_count > 0:
            opts["MaxCount"] = dbus.UInt16(min(max_count, 1000))
        tr_path, _ = pb.PullAll(str(tmp_file), opts, timeout=10)
        ok = _wait_obex_transfer(bus, str(tr_path), tmp_file, timeout_s=timeout_s)
        if not ok or not tmp_file.exists() or tmp_file.stat().st_size == 0:
            return (
                False,
                "Waiting for phone permission (tap Allow for Contacts/Call history on your phone).",
                str(cache_file),
            )
        if not vault.save(cache_file, tmp_file.read_bytes()):
            return False, "Your login keyring is locked, so nothing was saved.", str(cache_file)
        return True, "Synced over Bluetooth PBAP", str(cache_file)
    except Exception as exc:
        msg = str(exc)
        if "NoReply" in msg or "Timeout" in msg:
            msg = "Phone didn't reply in time — unlock it and allow Bluetooth Contacts access."
        return False, msg, str(cache_file)
    finally:
        tmp_file.unlink(missing_ok=True)
        if sess and client:
            try:
                client.RemoveSession(sess)
            except Exception:
                pass


def load_cached_contacts() -> list[Contact]:
    data = vault.load(CONTACTS_FILE)
    if not data:
        return []
    try:
        return parse_contacts(data.decode("utf-8", "replace"))
    except Exception:
        return []


def load_cached_calls() -> list[CallEntry]:
    data = vault.load(CALLS_FILE)
    if not data:
        return []
    try:
        return parse_calls(data.decode("utf-8", "replace"))
    except Exception:
        return []


def load_cached_messages() -> list[SmsMessage]:
    data = vault.load(MESSAGES_FILE)
    if not data:
        return []
    try:
        raw = json.loads(data)
        return [SmsMessage(**item) for item in raw]
    except Exception:
        return []


def _format_map_ts(raw: str) -> str:
    m = re.match(r"(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})", raw or "")
    if not m:
        return raw or ""
    y, mo, d, h, mi = m.groups()
    return f"{y}-{mo}-{d} {h}:{mi}"


@_locked
def sync_map_messages(
    address: str, folder: str = "inbox", max_count: int = 40
) -> tuple[bool, str, list[SmsMessage]]:
    """List & fetch SMS messages over standard OBEX MAP (non-blocking thread caller expected)."""
    _ensure_cache()
    sess = None
    client = None
    try:
        dbus = _dbus_mod()
        bus = dbus.SessionBus()
        client = dbus.Interface(
            bus.get_object("org.bluez.obex", "/org/bluez/obex"),
            "org.bluez.obex.Client1",
        )
        sess = client.CreateSession(address, {"Target": "map"}, timeout=6)
        ma = dbus.Interface(
            bus.get_object("org.bluez.obex", sess),
            "org.bluez.obex.MessageAccess1",
        )
        ma.SetFolder("telecom", timeout=5)
        ma.SetFolder("msg", timeout=5)
        listing = ma.ListMessages(
            folder,
            {
                "MaxCount": dbus.UInt16(max_count),
                "SubjectLength": dbus.Byte(255),
            },
            timeout=10,
        )
        msgs: list[SmsMessage] = []
        for obj_path, meta in listing.items():
            handle = str(obj_path).rsplit("/", 1)[-1]
            sender = str(meta.get("SenderAddress", "") or meta.get("Sender", "") or "")
            sender_name = str(meta.get("Sender", "") or sender)
            subject = str(meta.get("Subject", "") or "")
            ts = _format_map_ts(str(meta.get("Timestamp", "") or ""))
            read = bool(meta.get("Read", True))
            body = subject
            try:
                if len(subject.encode()) < 240:
                    raise LookupError  # listing already holds the whole text
                msg_if = dbus.Interface(
                    bus.get_object("org.bluez.obex", obj_path),
                    "org.bluez.obex.Message1",
                )
                with tempfile.NamedTemporaryFile(delete=False, dir=vault.RUNTIME) as tf:
                    tmp_path = Path(tf.name)
                tr_path, _ = msg_if.Get(str(tmp_path), True, timeout=5)
                if _wait_obex_transfer(bus, str(tr_path), tmp_path, timeout_s=4.0):
                    raw_bm = tmp_path.read_text("utf-8", "replace")
                    extracted = parse_bmessage_body(raw_bm)
                    if extracted:
                        body = extracted
                tmp_path.unlink(missing_ok=True)
            except Exception:
                pass
            msgs.append(
                SmsMessage(
                    handle=handle,
                    folder=folder,
                    sender=sender,
                    sender_name=sender_name,
                    subject=subject,
                    body=body,
                    timestamp=ts,
                    read=read,
                )
            )
        msgs.sort(key=lambda m: m.timestamp, reverse=True)
        vault.save(MESSAGES_FILE, json.dumps([asdict(m) for m in msgs]).encode())
        return True, f"Synced {len(msgs)} messages over Bluetooth MAP", msgs
    except Exception as exc:
        msg = str(exc)
        if "NoReply" in msg or "Timeout" in msg:
            msg = (
                "MAP timed out — check your phone for a Bluetooth 'Message access' prompt "
                "(Android sometimes needs screen unlock once)."
            )
        return False, msg, load_cached_messages()
    finally:
        if sess and client:
            try:
                client.RemoveSession(sess)
            except Exception:
                pass


@_locked
def send_sms_map(address: str, recipient: str, text: str) -> tuple[bool, str]:
    """Send an SMS over standard Bluetooth OBEX MAP PushMessage."""
    sess = None
    client = None
    tmp_path: Path | None = None
    try:
        dbus = _dbus_mod()
        bus = dbus.SessionBus()
        client = dbus.Interface(
            bus.get_object("org.bluez.obex", "/org/bluez/obex"),
            "org.bluez.obex.Client1",
        )
        sess = client.CreateSession(address, {"Target": "map"}, timeout=6)
        ma = dbus.Interface(
            bus.get_object("org.bluez.obex", sess),
            "org.bluez.obex.MessageAccess1",
        )
        ma.SetFolder("telecom", timeout=5)
        ma.SetFolder("msg", timeout=5)
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".bmsg", delete=False, encoding="utf-8", dir=vault.RUNTIME
        ) as tf:
            tf.write(build_bmessage(recipient, text))
            tmp_path = Path(tf.name)
        tr_path, _ = ma.PushMessage(str(tmp_path), "outbox", {}, timeout=12)
        if not _wait_obex_transfer(bus, str(tr_path), tmp_path, timeout_s=15):
            return False, "The phone rejected the message."
        return True, "Handed to the phone for sending"
    except Exception as exc:
        return False, f"MAP send failed: {exc}"
    finally:
        if tmp_path:
            tmp_path.unlink(missing_ok=True)
        if sess and client:
            try:
                client.RemoveSession(sess)
            except Exception:
                pass


# ---- Call control (oFono HFP first, optional user-enabled ADB bridge) ----

def call_backend_info() -> tuple[str, str]:
    """Return (mode_id, human_label) for call dialing."""
    try:
        dbus = _dbus_mod()
        bus = dbus.SystemBus()
        if bus.name_has_owner("org.ofono"):
            return "ofono", "Bluetooth HFP (oFono)"
    except Exception:
        pass
    cfg = load_config()
    if cfg.get("allow_adb_calls"):
        if adb_available(link_serial()):
            return "adb", "Calls ready"
        return "adb_offline", "Phone link offline"
    return "none", "Calling is off (see Settings)"


def adb_available(serial: str = "192.168.44.1:5555") -> bool:
    global _adb_cache
    now = time.monotonic()
    if now - _adb_cache[0] >= 4.0:
        try:
            out = subprocess.run(["adb", "devices"], capture_output=True, text=True, timeout=1.5).stdout
        except Exception:
            out = ""
        _adb_cache = (now, out)
    return f"{serial}\tdevice" in _adb_cache[1]


def link_state() -> dict:
    try:
        return json.loads(LINK_STATE_FILE.read_text())
    except Exception:
        return {}


def link_serial() -> str:
    """Best phone link right now: shared Wi-Fi or hotspot when chosen and up, otherwise Bluetooth."""
    for st in (hotspot_status(), link_state()):
        if st.get("serial") and adb_available(st["serial"]):
            return st["serial"]
    return load_config().get("adb_serial", "192.168.44.1:5555")


def link_mode() -> str:
    """bluetooth | wifi | hotspot, as chosen by the user."""
    if hotspot_status()["active"]:
        return "hotspot"
    return "wifi" if link_state().get("serial") else "bluetooth"


def _phone_wifi_ip() -> str:
    """Ask the phone over Bluetooth; otherwise use the address it had last time."""
    bt = load_config().get("adb_serial", "192.168.44.1:5555")
    out = _adb(bt, "shell", "ip -4 -o addr show wlan0", timeout=5).stdout
    m = re.search(r"inet (\d+\.\d+\.\d+\.\d+)", out)
    if m:
        return m.group(1)
    try:
        return (CACHE_DIR / "phone-lan-ip").read_text().strip()
    except OSError:
        return ""


def _adb_packet(cmd: bytes, arg0: int, arg1: int, data: bytes) -> bytes:
    n = int.from_bytes(cmd, "little")
    return struct.pack("<6I", n, arg0, arg1, len(data), sum(data), n ^ 0xFFFFFFFF) + data


def offers_encryption(ip: str, port: int, timeout: float = 4) -> bool:
    """True if this debug port insists on TLS (Android's Wireless debugging) rather than plain adb."""
    try:
        with socket.create_connection((ip, port), timeout=timeout) as s:
            s.sendall(_adb_packet(b"CNXN", 0x01000001, 1 << 20, b"host::features=shell_v2\0"))
            return s.recv(4) == b"STLS"
    except OSError:
        return False


def _find_encrypted_port(ip: str) -> int:
    """The port changes each time Wireless debugging starts, so look at what the phone listens on."""
    bt = load_config().get("adb_serial", "192.168.44.1:5555")
    ports = {int(p) for p in re.findall(r"\*:(\d+)\s", _adb(bt, "shell", "ss -ltn", timeout=5).stdout)}
    return next((p for p in sorted(ports - {53, 5555}, reverse=True) if offers_encryption(ip, p)), 0)


_asked_network = ""


def _wireless_debugging(wait: float) -> bool:
    """Switch Wireless debugging on over Bluetooth. On a new Wi-Fi box the phone asks the user first."""
    global _asked_network
    bt = load_config().get("adb_serial", "192.168.44.1:5555")
    get = "settings get global adb_wifi_enabled; cmd wifi status | grep -m1 -oE 'BSSID: [0-9a-f:]+'"
    out = _adb(bt, "shell", get, timeout=6).stdout.split("\n")
    if out[0].strip() == "1":
        return True
    network = out[1].strip() if len(out) > 1 else ""
    if not wait and network and network == _asked_network:
        return False  # already asked here and not allowed: do not nag every 30 seconds
    _asked_network = network
    _adb(bt, "shell", "settings", "put", "global", "adb_wifi_enabled", "1", timeout=6)
    end = time.monotonic() + max(wait, 2)
    while time.monotonic() < end:
        time.sleep(1)
        if _adb(bt, "shell", "settings", "get", "global", "adb_wifi_enabled", timeout=6).stdout.strip() == "1":
            _asked_network = ""
            return True
    return False


def wifi_enable(wait: float = 30) -> tuple[bool, str]:
    """Talk to the phone, encrypted, through the Wi-Fi network both devices are already on."""
    global _adb_cache
    if hotspot_status()["active"]:
        ok, msg = hotspot_disable()
        if not ok:
            return False, msg
        time.sleep(6)  # the phone needs a moment to rejoin its Wi-Fi
    bt = load_config().get("adb_serial", "192.168.44.1:5555")
    serial = ""
    if adb_available(bt):
        ip = _phone_wifi_ip()
        if not ip:
            return False, "The phone is not on Wi-Fi."
        if not _wireless_debugging(wait):
            return False, "On the phone, tick \"Always allow on this network\" and tap Allow, then try again."
        for _ in range(4):  # it takes a moment to start listening
            port = _find_encrypted_port(ip)
            if port:
                serial = f"{ip}:{port}"
                break
            time.sleep(1)
    else:
        try:
            last = WIFI_LINK_FILE.read_text().strip()
            ip, port = last.rsplit(":", 1)
            if offers_encryption(ip, int(port)):
                serial = last
        except (OSError, ValueError):
            pass
        if not serial:
            return False, "Turn on Bluetooth on the phone first. It is needed to set up the encrypted Wi-Fi link."
    if not serial:
        return False, "Could not reach the phone. Check that both are on the same Wi-Fi network."
    for _ in range(3):
        try:
            subprocess.run(["adb", "connect", serial], capture_output=True, timeout=10)
        except subprocess.TimeoutExpired:
            pass
        if _adb(serial, "get-state", timeout=4).stdout.strip() == "device":
            old = link_state().get("serial")
            LINK_STATE_FILE.write_text(json.dumps({"serial": serial}))
            WIFI_LINK_FILE.write_text(serial)
            if old and old != serial:
                _adb(old, "disconnect", old, timeout=5)
            _adb_cache = (0.0, "")
            return True, "Connected over the same Wi-Fi, encrypted. No mobile data used."
        time.sleep(1.5)
    return False, "The phone refused the encrypted link. Turn Wireless debugging off and on in Developer options."


def use_bluetooth() -> tuple[bool, str]:
    if hotspot_status()["active"]:
        ok, msg = hotspot_disable()
        if not ok:
            return False, msg
    serial = link_state().get("serial")
    LINK_STATE_FILE.unlink(missing_ok=True)
    if serial:
        _adb(serial, "disconnect", serial, timeout=5)
        bt = load_config().get("adb_serial", "192.168.44.1:5555")
        _adb(bt, "shell", "settings", "put", "global", "adb_wifi_enabled", "0", timeout=6)
    return True, "Using Bluetooth."


def keep_wifi_link() -> None:
    """Reconnect the chosen Wi-Fi link after a drop, following the phone if its address changed."""
    serial = link_state().get("serial")
    if not serial or hotspot_status()["active"]:
        return
    if adb_available(serial):
        # After a drop adb can keep listing a dead connection as "device".
        if _adb(serial, "shell", "echo ok", timeout=6).stdout.strip() == "ok":
            return
        try:
            subprocess.run(["adb", "disconnect", serial], capture_output=True, timeout=4)
        except Exception:
            pass
    wifi_enable(wait=0)


def place_call(number: str) -> tuple[bool, str]:
    clean = re.sub(r"[^\d+*#]", "", number.strip())
    if not clean:
        return False, "Enter a phone number first"
    mode, _ = call_backend_info()
    if mode == "ofono":
        try:
            dbus = _dbus_mod()
            bus = dbus.SystemBus()
            mgr = dbus.Interface(bus.get_object("org.ofono", "/"), "org.ofono.Manager")
            modems = mgr.GetModems()
            if not modems:
                return False, "No Bluetooth HFP modem registered in oFono"
            vcm = dbus.Interface(
                bus.get_object("org.ofono", modems[0][0]), "org.ofono.VoiceCallManager"
            )
            vcm.Dial(clean, "default", timeout=8)
            return True, f"Dialing {clean} over Bluetooth HFP"
        except Exception as exc:
            return False, str(exc)
    if mode == "adb":
        serial = link_serial()
        try:
            res = subprocess.run(
                [
                    "adb",
                    "-s",
                    serial,
                    "shell",
                    "am",
                    "start",
                    "-a",
                    "android.intent.action.CALL",
                    "-d",
                    f"tel:{clean}",
                ],
                capture_output=True,
                text=True,
                timeout=4,
            )
            if res.returncode == 0:
                return True, f"Dialing {clean} (audio routes to BT HFP)"
            return False, res.stderr.strip() or "ADB dial failed"
        except Exception as exc:
            return False, str(exc)
    return (
        False,
        "Direct HFP dialing needs oFono on Linux (PipeWire handles call audio only). "
        "Enable the optional ADB call bridge in the Device tab to dial from the dashboard.",
    )


def lookup_contact_name(number: str, contacts: list | None = None) -> str:
    """Resolve a phone number to a contact name using cached PBAP contacts."""
    digits = re.sub(r"\D", "", number or "")
    if not digits:
        return ""
    tail = digits[-9:] if len(digits) >= 9 else digits
    for c in load_cached_contacts() if contacts is None else contacts:
        for ph in c.phones:
            pd = re.sub(r"\D", "", ph)
            if not pd:
                continue
            if pd == digits or (len(tail) >= 7 and pd.endswith(tail)):
                return c.name
    return ""


def get_call_state() -> dict:
    """Return current call state: idle|ringing|active, number, resolved name, source."""
    # 1) Prefer standard Bluetooth oFono if available
    try:
        dbus = _dbus_mod()
        bus = dbus.SystemBus()
        if bus.name_has_owner("org.ofono"):
            mgr = dbus.Interface(bus.get_object("org.ofono", "/"), "org.ofono.Manager")
            modems = mgr.GetModems()
            if modems:
                vcm = dbus.Interface(
                    bus.get_object("org.ofono", modems[0][0]),
                    "org.ofono.VoiceCallManager",
                )
                for _path, props in vcm.GetCalls():
                    st = str(props.get("State", "")).lower()
                    num = str(props.get("LineIdentification", "") or "")
                    if st in ("incoming", "waiting"):
                        return {
                            "state": "ringing",
                            "number": num,
                            "name": lookup_contact_name(num),
                            "source": "ofono",
                        }
                    if st in ("active", "dialing", "alerting"):
                        return {
                            "state": "active",
                            "number": num,
                            "name": lookup_contact_name(num),
                            "source": "ofono",
                        }
            return {"state": "idle", "number": "", "name": "", "source": "ofono"}
    except Exception:
        pass

    # 2) Optional ADB bridge over Bluetooth PAN (fast, gives exact caller ID)
    cfg = load_config()
    if cfg.get("allow_adb_calls"):
        serial = link_serial()
        try:
            res = subprocess.run(
                [
                    "adb",
                    "-s",
                    serial,
                    "shell",
                    "dumpsys telephony.registry | grep -E 'mCallState=|mCallIncomingNumber='",
                ],
                capture_output=True,
                text=True,
                timeout=3.0,
            )
            if res.returncode == 0 and res.stdout:
                states = [int(x) for x in re.findall(r"mCallState=(\d+)", res.stdout)]
                nums = [
                    x.strip()
                    for x in re.findall(r"mCallIncomingNumber=([^\n\r]*)", res.stdout)
                    if x.strip()
                ]
                best = 0
                if 1 in states:
                    best = 1
                elif 2 in states:
                    best = 2
                num = nums[0] if nums else ""
                if best == 1:
                    return {
                        "state": "ringing",
                        "number": num,
                        "name": lookup_contact_name(num),
                        "source": "adb",
                    }
                if best == 2:
                    return {
                        "state": "active",
                        "number": num,
                        "name": lookup_contact_name(num),
                        "source": "adb",
                    }
                return {"state": "idle", "number": "", "name": "", "source": "adb"}
        except Exception:
            pass

    return {"state": "idle", "number": "", "name": "", "source": "none"}


def write_call_state_file(state: dict) -> None:
    try:
        CALL_STATE_FILE.write_text(json.dumps(state))
    except Exception:
        pass


def read_call_state_file() -> dict:
    try:
        if CALL_STATE_FILE.exists():
            return json.loads(CALL_STATE_FILE.read_text())
    except Exception:
        pass
    return {"state": "idle", "number": "", "name": "", "source": "none"}


def answer_call() -> tuple[bool, str]:
    mode, _ = call_backend_info()
    if mode == "ofono":
        try:
            dbus = _dbus_mod()
            bus = dbus.SystemBus()
            mgr = dbus.Interface(bus.get_object("org.ofono", "/"), "org.ofono.Manager")
            modems = mgr.GetModems()
            vcm = dbus.Interface(
                bus.get_object("org.ofono", modems[0][0]), "org.ofono.VoiceCallManager"
            )
            calls = vcm.GetCalls()
            for path, props in calls:
                if str(props.get("State", "")) in ("incoming", "waiting"):
                    vc = dbus.Interface(
                        bus.get_object("org.ofono", path), "org.ofono.VoiceCall"
                    )
                    vc.Answer()
                    return True, "Call answered"
            return False, "No incoming call"
        except Exception as exc:
            return False, str(exc)
    if mode == "adb":
        serial = link_serial()
        subprocess.run(
            ["adb", "-s", serial, "shell", "input", "keyevent", "KEYCODE_CALL"],
            capture_output=True,
            timeout=3,
        )
        return True, "Call answered"
    return False, "No call-control backend active (see Device tab)"


def hangup_call() -> tuple[bool, str]:
    mode, _ = call_backend_info()
    if mode == "ofono":
        try:
            dbus = _dbus_mod()
            bus = dbus.SystemBus()
            mgr = dbus.Interface(bus.get_object("org.ofono", "/"), "org.ofono.Manager")
            modems = mgr.GetModems()
            vcm = dbus.Interface(
                bus.get_object("org.ofono", modems[0][0]), "org.ofono.VoiceCallManager"
            )
            vcm.HangupAll()
            return True, "Hung up"
        except Exception as exc:
            return False, str(exc)
    if mode == "adb":
        serial = link_serial()
        subprocess.run(
            ["adb", "-s", serial, "shell", "input", "keyevent", "KEYCODE_ENDCALL"],
            capture_output=True,
            timeout=3,
        )
        # Immediately verify & publish updated state so UI/bar react fast
        for _ in range(3):
            time.sleep(0.18)
            st = get_call_state()
            write_call_state_file(st)
            if st.get("state") == "idle":
                return True, "Call ended"
        return True, "Hangup sent (waiting for phone status)"
    return False, "No call-control backend active (see Device tab)"


# ---- Phone helper: hotspot and tethering (runs as the adb shell user, no PIN) ----

PHONE_DIR = "/data/local/tmp"
PHONE_ASSETS = Path(__file__).resolve().parent / "phone"


def _adb(serial: str, *args: str, timeout: float = 15) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(["adb", "-s", serial, *args], capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(args, 124, "", "timed out")


def _nmcli(*args: str, timeout: float = 25) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(["nmcli", *args], capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(args, 124, "", "timed out")


def install_phone_helper(serial: str) -> bool:
    for src, dst in (("tether.jar", "phonedock-tether.jar"), ("keepalive.sh", "phonedock-keepalive.sh")):
        if _adb(serial, "push", str(PHONE_ASSETS / src), f"{PHONE_DIR}/{dst}").returncode:
            return False
    return True


def _tether(serial: str, *args: str) -> subprocess.CompletedProcess:
    return _adb(serial, "shell", f"CLASSPATH={PHONE_DIR}/phonedock-tether.jar app_process / Tether {' '.join(args)}", timeout=20)


def keepalive(action: str) -> tuple[bool, str]:
    """start|stop|status the on-phone loop that keeps Bluetooth tethering on (until the phone reboots)."""
    serial = link_serial()
    if action == "start" and not install_phone_helper(serial):
        return False, "Phone link not reachable."
    r = _adb(serial, "shell", f"sh {PHONE_DIR}/phonedock-keepalive.sh {action}")
    return r.returncode == 0, (r.stdout or r.stderr).strip()


def _current_wifi_conn() -> str:
    for line in _nmcli("-t", "-f", "TYPE,NAME", "connection", "show", "--active").stdout.splitlines():
        if line.startswith("802-11-wireless:"):
            return line.split(":", 1)[1].replace("\\:", ":")
    return ""


def _wifi_device() -> str:
    for line in _nmcli("-t", "-f", "DEVICE,TYPE", "device").stdout.splitlines():
        dev, _, kind = line.partition(":")
        if kind == "wifi":
            return dev
    return ""


def hotspot_status() -> dict:
    try:
        data = json.loads(HOTSPOT_STATE_FILE.read_text())
        if data.get("active"):
            return data
    except Exception:
        pass
    return {"active": False, "serial": "", "prev_wifi": ""}


def _write_hotspot_state(data: dict) -> None:
    HOTSPOT_STATE_FILE.write_text(json.dumps(data))


HOTSPOT_PROFILE = "phone-dock-hotspot"


def _scan_security(dev: str, ssid: str) -> str | None:
    """Security of a visible network ('' if open), or None if it is not in range."""
    _nmcli("device", "wifi", "rescan", "ifname", dev, "ssid", ssid, timeout=5)
    time.sleep(2)
    out = _nmcli("-t", "-e", "no", "-f", "SECURITY,SSID", "device", "wifi", "list", "ifname", dev, "--rescan", "no").stdout
    for line in out.splitlines():
        sec, _, name = line.partition(":")
        if name == ssid:
            return sec.strip()
    return None


def _join_wifi(dev: str, ssid: str, pw: str) -> tuple[bool, str]:
    """Join with our own profile. 'nmcli device wifi connect' can fail before trying on WPA3 networks."""
    sec = None
    for _ in range(8):
        sec = _scan_security(dev, ssid)
        if sec is not None:
            break
    if sec is None:
        return False, "it did not show up in a Wi-Fi scan"
    _nmcli("connection", "delete", "id", HOTSPOT_PROFILE)
    args = ["connection", "add", "type", "wifi", "con-name", HOTSPOT_PROFILE, "ifname", dev, "ssid", ssid,
            "connection.autoconnect", "no"]
    if pw:
        wpa3_only = "WPA3" in sec and "WPA2" not in sec
        args += ["wifi-sec.key-mgmt", "sae" if wpa3_only else "wpa-psk", "wifi-sec.psk", pw]
    r = _nmcli(*args)
    if r.returncode:
        return False, r.stderr.strip()[:120]
    for _ in range(3):
        r = _nmcli("--wait", "20", "connection", "up", "id", HOTSPOT_PROFILE)
        if r.returncode == 0:
            return True, ""
        time.sleep(1)
    return False, (r.stderr.strip().splitlines() or ["no reason given"])[0][:120]


def hotspot_enable() -> tuple[bool, str]:
    """Turn on the phone's own hotspot and move this computer's Wi-Fi onto it."""
    serial = load_config().get("adb_serial", "192.168.44.1:5555")
    if not install_phone_helper(serial):
        return False, "Phone link not reachable. Turn on Bluetooth tethering first."
    try:
        conf = json.loads(_tether(serial, "config").stdout)
    except ValueError:
        return False, "Could not read the phone's hotspot settings."
    ssid, pw = conf["ssid"], conf["passphrase"]
    dev, prev = _wifi_device(), _current_wifi_conn()
    if not dev:
        return False, "This computer has no Wi-Fi adapter."
    r = _tether(serial, "start", "wifi")
    if r.returncode:
        return False, f"The phone did not start its hotspot: {r.stderr.strip()[:120]}"
    # Record it now, so "off" can always undo a half-finished switch.
    state = {"active": True, "serial": "", "prev_wifi": prev, "ssid": ssid}
    _write_hotspot_state(state)
    joined, why = _join_wifi(dev, ssid, pw)
    if not joined:
        hotspot_disable()
        return False, f"The hotspot started but this computer could not join it ({why}). Restored {prev or 'Wi-Fi'}."
    gw = _nmcli("-g", "IP4.GATEWAY", "device", "show", dev).stdout.strip()
    if gw:
        subprocess.run(["adb", "connect", f"{gw}:5555"], capture_output=True, timeout=8)
        if _adb(f"{gw}:5555", "get-state", timeout=5).stdout.strip() == "device":
            state["serial"] = f"{gw}:5555"
            _write_hotspot_state(state)
    return True, "On the phone's hotspot. This uses mobile data."


def hotspot_disable() -> tuple[bool, str]:
    st = hotspot_status()
    prev, wifi_serial = st.get("prev_wifi", ""), st.get("serial", "")
    bt = load_config().get("adb_serial", "192.168.44.1:5555")
    stopped = any(_tether(s, "stop", "wifi").returncode == 0 for s in (bt, wifi_serial) if s)
    if wifi_serial:
        _adb(wifi_serial, "disconnect", wifi_serial, timeout=5)
    restored = not prev or prev == st.get("ssid") or _nmcli("connection", "up", "id", prev).returncode == 0
    _write_hotspot_state({"active": False, "serial": "", "prev_wifi": ""})
    if not stopped:
        return False, "Could not reach the phone. Turn its hotspot off by hand."
    return restored, "Hotspot off." + (f" Back on {prev}." if prev and restored else "" if restored else f" Could not rejoin {prev}.")


# ---- Call sound devices ----

EARBUD_FILE = Path(f"/run/user/{os.getuid()}/phone-car-earbuds.json")
CALL_STREAM_APP = "PhoneDockCall"  # client name of our own call streams


def _pactl_list(kind: str) -> list[dict]:
    try:
        out = subprocess.run(["pactl", "-f", "json", "list", kind], capture_output=True, text=True, timeout=3,
                             env={**os.environ, "LC_ALL": "C"}).stdout
        return json.loads(out)
    except Exception:
        return []


def _device_choices(devices: list[dict]) -> list[dict]:
    """One entry per usable jack or device. Speakers and earphones are ports of the same sound card."""
    res = []
    for d in devices:
        if d["name"].endswith(".monitor") or d.get("properties", {}).get("device.class") == "monitor":
            continue
        ports = [p for p in d.get("ports", []) if p.get("availability") != "not available"]
        for p in ports or [None]:
            label = d["description"]
            if p:
                built_in = d["name"].startswith("alsa_") and ".pci-" in d["name"]
                label = p["description"] if built_in else f"{d['description']} ({p['description']})" if len(ports) > 1 else label
            bt = re.match(r"bluez_\w+\.((?:\w\w_){5}\w\w)", d["name"])  # same id in music and call mode
            res.append({"id": f"bluez:{bt[1]}" if bt else f"{d['name']}|{p['name'] if p else ''}", "label": label, "device": d["name"], "index": d.get("index"),
                        "port": p["name"] if p else "", "current": not p or d.get("active_port") == p["name"]})
    return res


def _earbud_cards() -> dict[str, dict]:
    """Bluetooth headsets by address, with their call profile. The phone itself has none."""
    res = {}
    for c in _pactl_list("cards"):
        m = re.match(r"bluez_card\.(\w+)", c.get("name", ""))
        calls = [k for k, v in c.get("profiles", {}).items() if k.startswith("headset-head-unit") and v.get("available", True)]
        if m and calls:
            res[m[1]] = {"card": c["name"], "label": c.get("properties", {}).get("device.description", "Headset"),
                         "active": c.get("active_profile", ""), "call": sorted(calls, key=len)[0]}
    return res


def _with_sleeping_earbuds(choices: list[dict], cards: dict[str, dict]) -> list[dict]:
    """In music mode (or off) a headset has no microphone or sound device yet; list it anyway."""
    have = {c["id"] for c in choices}
    return choices + [{"id": f"bluez:{a}", "label": c["label"], "device": "", "index": None, "port": "", "current": False}
                      for a, c in cards.items() if f"bluez:{a}" not in have]


def end_call_audio() -> None:
    """Give earbuds their music quality back after a call."""
    try:
        cards = json.loads(EARBUD_FILE.read_text())
        EARBUD_FILE.unlink()
    except Exception:
        return
    for card, profile in cards.items():
        subprocess.run(["pactl", "set-card-profile", card, profile], capture_output=True, timeout=5)


def _pick(choices: list[dict], saved: str, default: str) -> dict | None:
    """The saved device if it is plugged in, else what the computer uses now."""
    for test in (lambda c: c["id"] == saved, lambda c: c["device"] == default and c["current"], lambda c: c["current"]):
        for c in choices:
            if test(c):
                return c
    return choices[0] if choices else None


def _is_call_stream(stream: dict) -> bool:
    p = stream.get("properties", {})
    return p.get("application.name") == CALL_STREAM_APP or str(p.get("node.name", "")).startswith("bluez_")


def call_audio(apply: bool = False) -> dict:
    """Devices for calls and the chosen one. With apply, move call sound (and nothing else) to it."""
    cfg = load_config()
    try:
        info = json.loads(subprocess.run(["pactl", "-f", "json", "info"], capture_output=True, text=True, timeout=3).stdout)
    except Exception:
        info = {}
    res = {}
    cards = _earbud_cards()
    if apply:
        for a, c in cards.items():
            if f"bluez:{a}" in (cfg.get("call_input"), cfg.get("call_output")) and not c["active"].startswith("headset-head-unit"):
                before = c["active"] if c["active"] != "off" else "a2dp-sink"
                EARBUD_FILE.write_text(json.dumps({c["card"]: before}))
                subprocess.run(["pactl", "set-card-profile", c["card"], c["call"]], capture_output=True, timeout=5)
                time.sleep(1)
    for key, kind, streams, default in (("output", "sinks", "sink-inputs", "default_sink_name"),
                                        ("input", "sources", "source-outputs", "default_source_name")):
        choices = _with_sleeping_earbuds(_device_choices(_pactl_list(kind)), cards)
        saved = cfg.get(f"call_{key}", "")
        chosen = _pick(choices, saved, info.get(default, ""))
        res[key] = {"choices": choices, "chosen": chosen["id"] if chosen else ""}
        if not apply or not chosen or not chosen["device"] or chosen["id"] != saved:
            continue
        one = kind[:-1]
        calls = [s for s in _pactl_list(streams) if _is_call_stream(s)]
        if calls and chosen["port"] and not chosen["current"]:
            subprocess.run(["pactl", f"set-{one}-port", chosen["device"], chosen["port"]], capture_output=True, timeout=3)
        for s in calls:
            if s.get(one) != chosen["index"]:
                subprocess.run(["pactl", f"move-{streams[:-1]}", str(s["index"]), chosen["device"]], capture_output=True, timeout=3)
    return res


def set_call_device(key: str, choice: str) -> None:
    """key: output | input. Remembered for later calls."""
    cfg = load_config()
    cfg[f"call_{key}"] = choice
    save_config(cfg)


WIFI_AUDIO_FILE = Path(f"/run/user/{os.getuid()}/phone-car-audio.json")


def _cmdline(pid: int) -> list[str]:
    try:
        return Path(f"/proc/{pid}/cmdline").read_bytes().decode(errors="replace").split("\0")
    except OSError:
        return []


def _is_audio_stream(args: list[str]) -> bool:
    return bool(args) and args[0].endswith("scrcpy") and "--no-video" in args


def wifi_audio_wanted() -> bool:
    return WIFI_AUDIO_FILE.exists()


def wifi_audio_pid() -> int:
    """Process playing the phone's sound over Wi-Fi, or 0."""
    try:
        pid = int(json.loads(WIFI_AUDIO_FILE.read_text())["pid"])
    except Exception:
        return 0
    return pid if _is_audio_stream(_cmdline(pid)) else 0


def _mirror_running(serial: str) -> bool:
    for p in Path("/proc").iterdir():
        if p.name.isdigit():
            a = _cmdline(int(p.name))
            if a and a[0].endswith("scrcpy") and serial in a and not {"--no-video", "--no-audio"} & set(a):
                return True
    return False


def wifi_audio_start() -> tuple[bool, str]:
    """Play the phone's sound on this computer without Bluetooth."""
    if wifi_audio_pid():
        return True, "Phone audio is already playing over Wi-Fi"
    serial = link_serial()
    if link_mode() == "bluetooth" or serial.startswith("192.168.44.") or not adb_available(serial):
        return False, "Choose Same Wi-Fi or Phone hotspot first"
    if _mirror_running(serial):
        return False, "Screen mirroring is already playing the phone's audio"
    base = Path.home() / ".local" / "opt" / "scrcpy"
    env = dict(os.environ)
    if (base / "bin" / "scrcpy").exists():
        exe = str(base / "bin" / "scrcpy")
        env["LD_LIBRARY_PATH"] = str(base / "lib")
        env["SCRCPY_SERVER_PATH"] = str(base / "share" / "scrcpy" / "scrcpy-server")
    else:
        exe = "scrcpy"
    try:
        # The buffer trades a little delay for fewer gaps on weak Wi-Fi.
        proc = subprocess.Popen(
            [exe, "-s", serial, "--no-video", "--no-window", "--no-control", "--require-audio", "--audio-buffer=200"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True, env=env,
        )
    except OSError as exc:
        return False, f"Could not start audio: {exc}"
    try:
        proc.wait(timeout=4)
        return False, "The phone did not send audio. Unlock it and try again"
    except subprocess.TimeoutExpired:
        WIFI_AUDIO_FILE.write_text(json.dumps({"pid": proc.pid}))
        return True, "Phone audio is playing on this computer over Wi-Fi"


def wifi_audio_stop() -> tuple[bool, str]:
    pid = wifi_audio_pid()
    WIFI_AUDIO_FILE.unlink(missing_ok=True)
    if pid:
        try:
            os.kill(pid, 15)
        except ProcessLookupError:
            pass
    return True, "Phone audio is back on the phone"


def keep_wifi_audio() -> None:
    """Restart the audio stream after a Wi-Fi drop, until the user turns it off."""
    if wifi_audio_wanted() and not wifi_audio_pid():
        wifi_audio_start()


def launch_scrcpy() -> tuple[bool, str]:
    scrcpy_bin = Path.home() / ".local" / "bin" / "scrcpy"
    cmd = [str(scrcpy_bin)] if scrcpy_bin.exists() else ["scrcpy"]
    serial = link_serial()
    if serial and adb_available(serial):
        cmd += ["-s", serial]
    if wifi_audio_pid():  # sound is already playing through the audio-only stream
        cmd.append("--no-audio")
    try:
        subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return True, "Launching screen mirror..."
    except Exception as exc:
        return False, str(exc)


def status_json() -> dict:
    p = active_phone()
    mode, label = call_backend_info()
    return {
        "connected": p is not None,
        "phone": asdict(p) if p else None,
        "call_backend": {"mode": mode, "label": label},
    }
