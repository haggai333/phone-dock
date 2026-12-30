"""Mirror phone notifications over the adb link (list is cheap; details are filtered on the phone)."""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path

STORE = Path(f"/run/user/{os.getuid()}/phone-car-notifications.json")  # RAM only, never on disk
MAX_KEEP = 60
SEP = "@@PHONEDOCK@@"
FLAG_ONGOING, FLAG_FOREGROUND, FLAG_SUMMARY = 0x2, 0x40, 0x200

LABELS = {
    "com.google.android.dialer": "Phone",
    "com.google.android.apps.messaging": "Messages",
    "com.google.android.gm": "Gmail",
    "com.whatsapp": "WhatsApp",
    "org.telegram.messenger": "Telegram",
    "com.instagram.android": "Instagram",
    "com.facebook.orca": "Messenger",
    "com.android.shell": "Phone test",
    "cn.tydic.ethiopay": "telebirr",
}
SMS_PACKAGES = {"com.google.android.apps.messaging", "com.android.mms", "com.samsung.android.messaging"}
SKIP_PACKAGES = {"android", "com.android.systemui"}
_FIELDS = r"android\.(title|text|bigText)=|^ *flags=|^ *when="


@dataclass
class Notification:
    key: str
    package: str
    app: str
    title: str
    text: str
    when: int
    flags: int = 0

    @property
    def signature(self) -> tuple[str, str]:
        return self.title, self.text

    @property
    def wanted(self) -> bool:
        if self.flags & (FLAG_ONGOING | FLAG_FOREGROUND | FLAG_SUMMARY):
            return False
        return self.package not in SKIP_PACKAGES and bool(self.title or self.text)


def app_label(package: str) -> str:
    if package in LABELS:
        return LABELS[package]
    parts = [p for p in package.split(".") if p not in {"com", "org", "net", "android", "app", "apps", "mobile", "google"}]
    return (parts[-1] if parts else package).replace("_", " ").title()


def _extra(block: str, name: str) -> str:
    m = re.search(
        rf"^ *android\.{name}=\w+ \((.*?)(?:\) *$(?=\n *(?:android\.|flags=|when=|[\w.]+=|--)|\s*\Z)|\s*\Z)", block, re.S | re.M
    )
    return m.group(1).strip() if m else ""


def parse(key: str, block: str) -> Notification:
    block = block.replace("\r", "")
    package = key.split("|")[1] if key.count("|") >= 2 else key
    flags = [int(x, 16) for x in re.findall(r"^ *flags=0x([0-9a-fA-F]+)", block, re.M)]
    when = re.search(r"^ *when=(\d+)", block, re.M)
    return Notification(
        key=key,
        package=package,
        app=app_label(package),
        title=_extra(block, "title"),
        text=_extra(block, "text") or _extra(block, "bigText"),
        when=int(when.group(1)) if when else 0,
        flags=flags[0] if flags else 0,
    )


def _adb(serial: str, script: str, timeout: float = 10) -> str:
    r = subprocess.run(["adb", "-s", serial, "shell", script], capture_output=True, text=True, errors="replace", timeout=timeout)
    if r.returncode not in (0, 1):  # 1 = last grep matched nothing
        raise OSError(r.stderr.strip() or "adb failed")
    return r.stdout


def fetch(serial: str) -> list[Notification]:
    listing = _adb(serial, "cmd notification list")
    keys = [k.strip() for k in listing.replace("\r", "").split("\n") if re.match(r"-?\d+\|[^|]+\|", k)]
    keys = [k for k in keys if k.split("|")[1] not in SKIP_PACKAGES][:40]
    if not keys:
        return []
    script = "; ".join(
        f"echo {SEP}; cmd notification get {shlex.quote(k)} | grep -E -A 8 {shlex.quote(_FIELDS)}" for k in keys
    )
    blocks = _adb(serial, script).split(SEP)[1:]
    return [parse(k, b) for k, b in zip(keys, blocks)]


class Tracker:
    """Turns successive snapshots into 'new or changed' events. The first snapshot is silent."""

    def __init__(self) -> None:
        self._seen: dict[str, tuple[str, str]] = {}
        self._primed = False

    def update(self, items: list[Notification]) -> list[Notification]:
        wanted = [n for n in items if n.wanted]
        fresh = [n for n in wanted if self._seen.get(n.key) != n.signature] if self._primed else []
        self._seen = {n.key: n.signature for n in wanted}
        self._primed = True
        return fresh


def save(items: list[Notification]) -> None:
    items = sorted((n for n in items if n.wanted), key=lambda n: n.when, reverse=True)[:MAX_KEEP]
    data = json.dumps([asdict(n) for n in items])
    try:
        if STORE.exists() and STORE.read_text() == data:
            return
        tmp = STORE.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(data)
        tmp.replace(STORE)
    except OSError:
        pass


def load() -> list[Notification]:
    try:
        return [Notification(**d) for d in json.loads(STORE.read_text())]
    except Exception:
        return []


def popup(n: Notification) -> None:
    title = f"{n.app}: {n.title}" if n.title else n.app
    body = n.text[:300].replace("&", "&amp;").replace("<", "&lt;")
    subprocess.run(["notify-send", "-a", "Phone Dock", "-i", "phone", "--", title, body], capture_output=True, timeout=3)
