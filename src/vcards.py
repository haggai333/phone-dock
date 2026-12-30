"""Lightweight vCard (PBAP) and bMessage (MAP) parsers."""
from __future__ import annotations

import datetime as dt
import quopri
import re
from dataclasses import dataclass, field


@dataclass
class Contact:
    name: str
    phones: list[str] = field(default_factory=list)


@dataclass
class CallEntry:
    name: str
    number: str
    kind: str  # "DIALED", "RECEIVED", "MISSED", "UNKNOWN"
    timestamp: str  # formatted local string
    sort_key: str  # raw YYYYMMDDTHHMMSS for sorting


def _unfold(text: str) -> list[str]:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    out: list[str] = []
    for line in text.split("\n"):
        if line.startswith((" ", "\t")) and out:
            out[-1] += line[1:]
        else:
            out.append(line)
    return out


def _decode_val(params: str, val: str) -> str:
    if "QUOTED-PRINTABLE" in params.upper():
        try:
            val = quopri.decodestring(val.encode("latin-1", "ignore")).decode(
                "utf-8", "replace"
            )
        except Exception:
            pass
    return val.replace("\\;", ";").replace("\\,", ",").replace("\\n", " ").strip()


def _format_irmc_ts(raw: str) -> str:
    m = re.match(r"(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})", raw.strip())
    if not m:
        return raw.strip()
    try:
        d = dt.datetime(*map(int, m.groups()))
        today = dt.date.today()
        if d.date() == today:
            return d.strftime("Today %H:%M")
        if d.date() == today - dt.timedelta(days=1):
            return d.strftime("Yesterday %H:%M")
        return d.strftime("%b %d %H:%M")
    except ValueError:
        return raw.strip()


def _split_vcards(raw: str) -> list[list[str]]:
    cards: list[list[str]] = []
    cur: list[str] | None = None
    for line in _unfold(raw):
        upper = line.strip().upper()
        if upper == "BEGIN:VCARD":
            cur = []
        elif upper == "END:VCARD":
            if cur is not None:
                cards.append(cur)
            cur = None
        elif cur is not None and line.strip():
            cur.append(line)
    return cards


def parse_contacts(raw: str) -> list[Contact]:
    seen: set[tuple[str, tuple[str, ...]]] = set()
    contacts: list[Contact] = []
    for lines in _split_vcards(raw):
        fn = ""
        n_val = ""
        phones: list[str] = []
        for line in lines:
            if ":" not in line:
                continue
            head, val = line.split(":", 1)
            key = head.split(";", 1)[0].upper()
            decoded = _decode_val(head, val)
            if key == "FN" and decoded:
                fn = decoded
            elif key == "N" and not n_val and decoded:
                parts = [p.strip() for p in decoded.split(";") if p.strip()]
                if parts:
                    n_val = " ".join(reversed(parts[:2])) if len(parts) >= 2 else parts[0]
            elif key == "TEL" and decoded:
                clean = re.sub(r"[^\d+*#]", "", decoded)
                if clean and clean not in phones:
                    phones.append(clean)
        name = (fn or n_val).strip()
        if not name and phones:
            name = phones[0]
        if not phones:
            continue
        sig = (name.lower(), tuple(phones))
        if sig in seen:
            continue
        seen.add(sig)
        contacts.append(Contact(name=name, phones=phones))
    contacts.sort(key=lambda c: c.name.lower())
    return contacts


def parse_calls(raw: str) -> list[CallEntry]:
    entries: list[CallEntry] = []
    for lines in _split_vcards(raw):
        name = ""
        number = ""
        kind = "UNKNOWN"
        sort_key = ""
        for line in lines:
            if ":" not in line:
                continue
            head, val = line.split(":", 1)
            key = head.split(";", 1)[0].upper()
            decoded = _decode_val(head, val)
            if key == "FN" and decoded:
                name = decoded.strip()
            elif key == "N" and not name and decoded:
                name = decoded.replace(";", " ").strip()
            elif key == "TEL" and not number and decoded:
                number = decoded.strip()
            elif key == "X-IRMC-CALL-DATETIME":
                m = re.search(r"TYPE=([A-Z]+)", head.upper())
                if m:
                    kind = m.group(1)
                sort_key = decoded.strip()
        if not number and not name:
            continue
        entries.append(
            CallEntry(
                name=name.strip(),
                number=number.strip(),
                kind=kind,
                timestamp=_format_irmc_ts(sort_key),
                sort_key=sort_key,
            )
        )
    entries.sort(key=lambda e: e.sort_key, reverse=True)
    return entries


def parse_bmessage_body(raw: str) -> str:
    """Extract the plain-text SMS body from an OBEX MAP bMessage payload."""
    normalized = raw.replace("\r\n", "\n").replace("\r", "\n")
    m = re.search(r"BEGIN:MSG\n(.*?)\nEND:MSG", normalized, re.S)
    if m:
        return m.group(1).strip()
    return normalized.strip()


def build_bmessage(recipient: str, text: str) -> str:
    """Build a minimal standard OBEX MAP v1.0 bMessage for sending SMS."""
    body = text.replace("\r\n", "\n").replace("\n", "\r\n")
    body_bytes = body.encode("utf-8")
    length = len(body_bytes) + 22  # includes BEGIN:MSG\r\n ... \r\nEND:MSG\r\n
    return (
        "BEGIN:BMSG\r\n"
        "VERSION:1.0\r\n"
        "STATUS:UNREAD\r\n"
        "TYPE:SMS_GSM\r\n"
        "FOLDER:telecom/msg/outbox\r\n"
        "BEGIN:VCARD\r\n"
        "VERSION:2.1\r\n"
        f"TEL:{recipient}\r\n"
        "END:VCARD\r\n"
        "BEGIN:BENV\r\n"
        "BEGIN:BBODY\r\n"
        "ENCODING:8BIT\r\n"
        f"LENGTH:{length}\r\n"
        "BEGIN:MSG\r\n"
        f"{body}\r\n"
        "END:MSG\r\n"
        "END:BBODY\r\n"
        "END:BENV\r\n"
        "END:BMSG\r\n"
    )
