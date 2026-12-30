"""Standard Bluetooth backend (BlueZ, AVRCP, OBEX PBAP/MAP, optional oFono/ADB call bridge)."""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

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


def _write_private(path: Path, text: str) -> None:
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    tmp.replace(path)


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
    cache_file = CACHE_DIR / ("contacts.vcf" if kind == "pb" else "calls.vcf")
    tmp_file = CACHE_DIR / f".{kind}.tmp.vcf"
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
        tmp_file.replace(cache_file)
        return True, "Synced over Bluetooth PBAP", str(cache_file)
    except Exception as exc:
        msg = str(exc)
        if "NoReply" in msg or "Timeout" in msg:
            msg = "Phone didn't reply in time — unlock it and allow Bluetooth Contacts access."
        return False, msg, str(cache_file)
    finally:
        if sess and client:
            try:
                client.RemoveSession(sess)
            except Exception:
                pass


def load_cached_contacts() -> list[Contact]:
    f = CACHE_DIR / "contacts.vcf"
    if not f.exists():
        return []
    try:
        return parse_contacts(f.read_text("utf-8", "replace"))
    except Exception:
        return []


def load_cached_calls() -> list[CallEntry]:
    f = CACHE_DIR / "calls.vcf"
    if not f.exists():
        return []
    try:
        return parse_calls(f.read_text("utf-8", "replace"))
    except Exception:
        return []


def load_cached_messages() -> list[SmsMessage]:
    f = CACHE_DIR / "messages.json"
    if not f.exists():
        return []
    try:
        raw = json.loads(f.read_text("utf-8"))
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
    cache_file = CACHE_DIR / "messages.json"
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
                with tempfile.NamedTemporaryFile(delete=False) as tf:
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
        _write_private(cache_file, json.dumps([asdict(m) for m in msgs]))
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
            mode="w", suffix=".bmsg", delete=False, encoding="utf-8"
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


def wifi_enable() -> tuple[bool, str]:
    """Talk to the phone through the Wi-Fi network both devices are already on."""
    global _adb_cache
    if hotspot_status()["active"]:
        ok, msg = hotspot_disable()
        if not ok:
            return False, msg
        time.sleep(6)  # the phone needs a moment to rejoin its Wi-Fi
    ip = _phone_wifi_ip()
    if not ip:
        return False, "The phone is not on Wi-Fi."
    serial = f"{ip}:5555"
    for _ in range(3):
        try:
            subprocess.run(["adb", "connect", serial], capture_output=True, timeout=5)
        except subprocess.TimeoutExpired:
            pass
        if _adb(serial, "get-state", timeout=4).stdout.strip() == "device":
            LINK_STATE_FILE.write_text(json.dumps({"serial": serial}))
            _adb_cache = (0.0, "")
            return True, "Connected over the same Wi-Fi. No mobile data used."
        time.sleep(1.5)
    return False, "Could not reach the phone. Check that both are on the same Wi-Fi network."


def use_bluetooth() -> tuple[bool, str]:
    if hotspot_status()["active"]:
        ok, msg = hotspot_disable()
        if not ok:
            return False, msg
    serial = link_state().get("serial")
    LINK_STATE_FILE.unlink(missing_ok=True)
    if serial:
        _adb(serial, "disconnect", serial, timeout=5)
    return True, "Using Bluetooth."


def keep_wifi_link() -> None:
    """Reconnect the chosen Wi-Fi link after a drop, following the phone if its address changed."""
    serial = link_state().get("serial")
    if serial and not hotspot_status()["active"] and not adb_available(serial):
        wifi_enable()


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


def launch_scrcpy() -> tuple[bool, str]:
    scrcpy_bin = Path.home() / ".local" / "bin" / "scrcpy"
    cmd = [str(scrcpy_bin)] if scrcpy_bin.exists() else ["scrcpy"]
    serial = link_serial()
    if serial and adb_available(serial):
        cmd += ["-s", serial]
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
