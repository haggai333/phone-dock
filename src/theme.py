"""Everything visual comes from the active desktop theme (Xresources, set by the theme switcher)."""
from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass

DEFAULT_FONT = "JetBrainsMonoNL Nerd Font"


@dataclass(frozen=True)
class Palette:
    bg: str = "#222222"
    fg: str = "#ffffff"
    dim: str = "#aaaaaa"
    active: str = "#333333"
    disabled: str = "#555555"
    accent: str = "#ff5555"
    good: str = "#50fa7b"
    alert: str = "#ffb86c"
    focus: str = "#285577"
    focus_text: str = "#ffffff"
    font: str = DEFAULT_FONT


def _rgb(c: str) -> tuple[int, int, int]:
    return tuple(int(c[i:i + 2], 16) for i in (1, 3, 5))


def mix(a: str, b: str, t: float) -> str:
    return "#" + "".join(f"{round(x + (y - x) * t):02x}" for x, y in zip(_rgb(a), _rgb(b)))


def _lum(c: str) -> float:
    ch = [v / 255 / 12.92 if v / 255 <= 0.03928 else ((v / 255 + 0.055) / 1.055) ** 2.4 for v in _rgb(c)]
    return 0.2126 * ch[0] + 0.7152 * ch[1] + 0.0722 * ch[2]


def contrast(a: str, b: str) -> float:
    hi, lo = sorted((_lum(a), _lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def ink(bg: str, p: Palette) -> str:
    """Readable text colour for a coloured background."""
    return max((p.bg, p.fg, "#000000", "#ffffff"), key=lambda c: (contrast(c, bg) >= 4.5, c in (p.bg, p.fg), contrast(c, bg)))


def load_xrdb() -> dict[str, str]:
    try:
        out = subprocess.run(["xrdb", "-query"], capture_output=True, text=True, timeout=1.5).stdout
    except Exception:
        return {}
    return {k.strip(): v.strip() for k, _, v in (ln.partition(":") for ln in out.splitlines())}


def get_palette() -> Palette:
    x, d = load_xrdb(), Palette()

    def col(key: str, default: str) -> str:
        v = x.get(key, "")
        if re.fullmatch(r"#[0-9a-fA-F]{3}", v):
            v = "#" + "".join(c * 2 for c in v[1:])
        return v.lower() if re.fullmatch(r"#[0-9a-fA-F]{6}", v) else default

    bg, fg = col("theme.background", d.bg), col("theme.foreground", d.fg)
    active = col("theme.active", d.active)
    if contrast(fg, active) < 4.5:  # some themes use a bright colour here; keep panels readable
        active = mix(bg, fg, 0.12)
    focus = col("theme.i3.focused", d.focus)
    m = re.match(r"(?:pango:)?(.+?)\s+[\d.]+$", x.get("theme.i3.font", ""))
    p = Palette(bg, fg, col("theme.foregroundAlt", d.dim), active, col("theme.disabled", d.disabled),
                col("theme.accent", d.accent), col("theme.accent2", d.good), col("theme.alert", d.alert), focus,
                font=m.group(1) if m else DEFAULT_FONT)
    return Palette(**{**p.__dict__, "focus_text": ink(focus, p)})


def build_stylesheet(p: Palette) -> str:
    line = mix(p.bg, p.fg, 0.16)
    panel = mix(p.bg, p.fg, 0.035)
    hover = mix(p.bg, p.active, 0.6)
    return f"""
    * {{ font-family: "{p.font}", "{DEFAULT_FONT}", "Noto Sans Ethiopic", monospace; font-size: 13px; outline: none; }}
    QWidget {{ color: {p.fg}; }}
    QLabel {{ background: transparent; }}
    QToolTip {{ background: {p.bg}; color: {p.fg}; border: 1px solid {line}; padding: 4px; }}
    QMainWindow, QWidget#rootBg {{ background: {p.bg}; }}
    QScrollArea {{ background: {p.bg}; border: none; }}
    QFrame#sidebar {{ background: {p.bg}; border: none; border-right: 1px solid {line}; }}
    QFrame#card, QFrame#cardSubtle {{ background: {panel}; border: 1px solid {line}; }}
    QFrame#popupShell {{ background: {p.bg}; border: 2px solid {p.focus}; }}
    QFrame#rule {{ background: {line}; border: none; max-height: 1px; min-height: 1px; }}
    QFrame#statusBanner, QFrame#statusBannerOk {{ background: {panel}; border: none; border-left: 3px solid {p.alert}; }}
    QFrame#statusBannerOk {{ border-left-color: {p.good}; }}
    QLabel#pageTitle, QLabel#sectionTitle {{ font-size: 18px; font-weight: 700; }}
    QLabel#cardTitle {{ font-weight: 700; }}
    QLabel#strong {{ font-size: 15px; font-weight: 700; }}
    QLabel#muted, QLabel#pill {{ color: {p.dim}; font-size: 12px; }}
    QLabel#art {{ background: {p.active}; color: {p.dim}; font-size: 22px; }}
    QLabel#art[playing="true"] {{ color: {p.accent}; }}

    QPushButton {{ background: transparent; border: none; }}
    QPushButton#navBtn, QPushButton#menuRow {{ text-align: left; padding: 9px 14px; border-left: 3px solid transparent; color: {p.dim}; }}
    QPushButton#menuRow {{ color: {p.fg}; }}
    QPushButton#navBtn:hover, QPushButton#menuRow:hover, QPushButton#navBtn:focus, QPushButton#menuRow:focus {{ background: {hover}; color: {p.fg}; }}
    QPushButton#navBtn[active="true"] {{ background: {p.active}; color: {p.fg}; border-left-color: {p.accent}; font-weight: 700; }}
    QPushButton#actionBtn, QPushButton#mediaBtn, QPushButton#mediaPlayBtn, QPushButton#dialKey {{
        background: {p.active}; border: 1px solid {line}; padding: 7px 12px; }}
    QPushButton#mediaBtn, QPushButton#mediaPlayBtn, QPushButton#dialKey {{ padding: 0; font-size: 17px; }}
    QPushButton#dialKey {{ font-size: 19px; }}
    QPushButton#actionBtn:hover, QPushButton#mediaBtn:hover, QPushButton#mediaPlayBtn:hover, QPushButton#dialKey:hover,
    QPushButton#actionBtn:focus, QPushButton#dialKey:focus {{ border-color: {p.dim}; }}
    QPushButton:disabled {{ color: {p.disabled}; }}
    QPushButton#linkBtn {{ background: {panel}; border: 1px solid {line}; padding: 8px 12px; color: {p.dim}; }}
    QPushButton#linkBtn:hover {{ color: {p.fg}; border-color: {p.dim}; }}
    QPushButton#linkBtn[active="true"], QPushButton#primaryBtn {{
        background: {p.focus}; color: {p.focus_text}; border: 1px solid {p.focus}; padding: 8px 14px; font-weight: 700; }}
    QPushButton#primaryBtn:hover {{ border-color: {p.fg}; }}
    QPushButton#callBtn {{ background: {p.good}; color: {ink(p.good, p)}; font-size: 20px; border: 1px solid {p.good}; }}
    QPushButton#hangupBtn {{ background: {p.accent}; color: {ink(p.accent, p)}; font-size: 20px; border: 1px solid {p.accent}; }}
    QPushButton#callBtn:hover, QPushButton#hangupBtn:hover {{ border-color: {p.fg}; }}

    QLineEdit, QTextEdit {{ background: {p.bg}; border: 1px solid {line}; padding: 8px 10px;
        selection-background-color: {p.focus}; selection-color: {p.focus_text}; }}
    QLineEdit:focus, QTextEdit:focus {{ border-color: {p.focus}; }}
    QLineEdit#dialDisplay {{ font-size: 22px; padding: 9px; }}
    QListWidget {{ background: transparent; border: none; }}
    QListWidget::item {{ border: none; border-bottom: 1px solid {line}; padding: 9px 10px; color: {p.fg}; }}
    QListWidget::item:hover {{ background: {hover}; }}
    QListWidget::item:selected {{ background: {p.focus}; color: {p.focus_text}; }}
    QScrollBar:vertical {{ background: transparent; width: 6px; margin: 0; }}
    QScrollBar::handle:vertical {{ background: {p.disabled}; min-height: 24px; }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
    QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
    QSlider::groove:horizontal {{ height: 4px; background: {p.active}; }}
    QSlider::sub-page:horizontal {{ background: {p.accent}; }}
    QSlider::handle:horizontal {{ width: 10px; height: 16px; margin: -6px 0; background: {p.fg}; }}
    QProgressBar {{ background: {p.active}; border: none; }}
    QProgressBar::chunk {{ background: {p.accent}; }}
    QCheckBox {{ spacing: 9px; }}
    QCheckBox::indicator {{ width: 14px; height: 14px; border: 1px solid {p.dim}; background: {p.bg}; }}
    QCheckBox::indicator:checked {{ background: {p.accent}; border-color: {p.accent}; }}

    QFrame#callShell {{ background: {p.bg}; border: 2px solid {p.focus}; }}
    QFrame#callShell[ringing="true"] {{ border-color: {p.good}; }}
    QFrame#callShell[pulse="true"] {{ border-color: {line}; }}
    QLabel#callState {{ color: {p.dim}; font-size: 11px; }}
    QLabel#callName {{ font-size: 17px; font-weight: 700; }}
    """
