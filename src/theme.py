"""Active desktop theme reader and Apple Phone Dock-inspired dark Qt styling."""
from __future__ import annotations

import subprocess
from dataclasses import dataclass


@dataclass(frozen=True)
class Palette:
    bg: str = "#0c0d11"
    surface: str = "#161820"
    surface_alt: str = "#1f222d"
    surface_hover: str = "#272b38"
    border: str = "#2a2e3b"
    text: str = "#f5f7fa"
    text_dim: str = "#98a0b3"
    accent: str = "#2e9fff"
    accent_green: str = "#34c759"
    accent_red: str = "#ff453a"
    accent_orange: str = "#ff9f0a"
    accent_purple: str = "#bf5af2"
    accent_teal: str = "#5ac8fa"
    bar_bg: str = "#222222"
    bar_fg: str = "#ffffff"
    bar_dim: str = "#aaaaaa"
    bar_disabled: str = "#555555"


def load_xrdb() -> dict[str, str]:
    vals: dict[str, str] = {}
    try:
        out = subprocess.run(
            ["xrdb", "-query"], capture_output=True, text=True, timeout=1.5
        ).stdout
        for line in out.splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                vals[k.strip()] = v.strip()
    except Exception:
        pass
    return vals


def get_palette() -> Palette:
    x = load_xrdb()
    return Palette(
        accent=x.get("theme.i3.indicator", "#2e9fff"),
        accent_green=x.get("theme.accent2", "#34c759"),
        accent_red=x.get("theme.accent", "#ff453a"),
        accent_orange=x.get("theme.alert", "#ff9f0a"),
        bar_bg=x.get("theme.background", "#222222"),
        bar_fg=x.get("theme.foreground", "#ffffff"),
        bar_dim=x.get("theme.foregroundAlt", "#aaaaaa"),
        bar_disabled=x.get("theme.disabled", "#555555"),
    )


def build_stylesheet(p: Palette) -> str:
    return f"""
    QWidget {{
        color: {p.text};
        font-family: "JetBrainsMono NL Nerd Font", "Noto Sans", "Segoe UI", sans-serif;
        font-size: 13px;
    }}
    QMainWindow, QWidget#rootBg {{
        background-color: {p.bg};
    }}
    QFrame#sidebar {{
        background-color: #101218;
        border-right: 1px solid {p.border};
    }}
    QFrame#card {{
        background-color: {p.surface};
        border: 1px solid {p.border};
        border-radius: 18px;
    }}
    QFrame#cardSubtle {{
        background-color: {p.surface_alt};
        border: 1px solid {p.border};
        border-radius: 14px;
    }}
    QFrame#popupShell {{
        background-color: #12141b;
        border: 1px solid #353b4d;
        border-radius: 18px;
    }}
    QFrame#statusBanner {{
        background-color: #241f14;
        border: 1px solid #594418;
        border-radius: 12px;
    }}
    QFrame#statusBannerOk {{
        background-color: #122419;
        border: 1px solid #225435;
        border-radius: 12px;
    }}
    QLabel#clockLabel {{
        font-size: 20px;
        font-weight: 700;
        color: {p.text};
    }}
    QLabel#bigClock {{
        font-size: 38px;
        font-weight: 700;
        color: {p.text};
    }}
    QLabel#sectionTitle {{
        font-size: 19px;
        font-weight: 700;
        color: {p.text};
    }}
    QLabel#cardTitle {{
        font-size: 15px;
        font-weight: 700;
        color: {p.text};
    }}
    QLabel#muted {{
        color: {p.text_dim};
        font-size: 12px;
    }}
    QLabel#pill {{
        background-color: {p.surface_alt};
        border: 1px solid {p.border};
        border-radius: 10px;
        padding: 3px 10px;
        font-size: 11px;
        font-weight: 600;
        color: {p.text};
    }}
    QPushButton#navBtn {{
        background-color: transparent;
        border: none;
        border-radius: 14px;
        padding: 8px;
        color: {p.text_dim};
        font-size: 19px;
    }}
    QPushButton#navBtn:hover {{
        background-color: {p.surface_alt};
        color: {p.text};
    }}
    QPushButton#navBtn[active="true"] {{
        background-color: {p.surface_hover};
        color: {p.text};
        border: 1px solid {p.accent};
    }}
    QPushButton#carTile {{
        background-color: {p.surface};
        border: 1px solid {p.border};
        border-radius: 20px;
        padding: 14px 10px;
        text-align: center;
    }}
    QPushButton#carTile:hover {{
        background-color: {p.surface_hover};
        border: 1px solid #454d63;
    }}
    QPushButton#carTile:pressed {{
        background-color: #2f3547;
    }}
    QPushButton#popupTile {{
        background-color: {p.surface};
        border: 1px solid {p.border};
        border-radius: 14px;
        padding: 10px 6px;
    }}
    QPushButton#popupTile:hover {{
        background-color: {p.surface_hover};
        border: 1px solid {p.accent};
    }}
    QPushButton#actionBtn {{
        background-color: {p.surface_alt};
        border: 1px solid {p.border};
        border-radius: 12px;
        padding: 8px 14px;
        font-weight: 600;
        color: {p.text};
    }}
    QPushButton#actionBtn:hover {{
        background-color: {p.surface_hover};
        border: 1px solid #464e66;
    }}
    QPushButton#primaryBtn {{
        background-color: {p.accent};
        border: none;
        border-radius: 12px;
        padding: 9px 16px;
        font-weight: 700;
        color: #0b0e14;
    }}
    QPushButton#primaryBtn:hover {{
        background-color: #54b2ff;
    }}
    QPushButton#callBtn {{
        background-color: {p.accent_green};
        border: none;
        border-radius: 30px;
        font-size: 20px;
        font-weight: 700;
        color: #07190c;
    }}
    QPushButton#callBtn:hover {{
        background-color: #46d869;
    }}
    QPushButton#hangupBtn {{
        background-color: {p.accent_red};
        border: none;
        border-radius: 30px;
        font-size: 18px;
        font-weight: 700;
        color: #ffffff;
    }}
    QPushButton#hangupBtn:hover {{
        background-color: #ff6259;
    }}
    QPushButton#dialKey {{
        background-color: {p.surface_alt};
        border: 1px solid {p.border};
        border-radius: 30px;
        font-size: 20px;
        font-weight: 700;
        color: {p.text};
    }}
    QPushButton#dialKey:hover {{
        background-color: {p.surface_hover};
        border: 1px solid #4b546e;
    }}
    QPushButton#dialKey:pressed {{
        background-color: #363d52;
    }}
    QPushButton#mediaBtn {{
        background-color: {p.surface_alt};
        border: 1px solid {p.border};
        border-radius: 22px;
        font-size: 16px;
        color: {p.text};
    }}
    QPushButton#mediaBtn:hover {{
        background-color: {p.surface_hover};
    }}
    QPushButton#mediaPlayBtn {{
        background-color: {p.text};
        border: none;
        border-radius: 26px;
        font-size: 18px;
        font-weight: 700;
        color: #0c0d11;
    }}
    QPushButton#mediaPlayBtn:hover {{
        background-color: #dbe2ee;
    }}
    QLineEdit, QTextEdit {{
        background-color: {p.surface_alt};
        border: 1px solid {p.border};
        border-radius: 12px;
        padding: 9px 12px;
        color: {p.text};
        selection-background-color: {p.accent};
    }}
    QLineEdit:focus, QTextEdit:focus {{
        border: 1px solid {p.accent};
    }}
    QLineEdit#dialDisplay {{
        background-color: {p.surface};
        border: 1px solid {p.border};
        border-radius: 14px;
        padding: 10px 14px;
        font-size: 26px;
        font-weight: 700;
        letter-spacing: 1px;
    }}
    QListWidget {{
        background-color: transparent;
        border: none;
        outline: none;
    }}
    QListWidget::item {{
        background-color: {p.surface};
        border: 1px solid {p.border};
        border-radius: 14px;
        padding: 10px 14px;
        margin-bottom: 6px;
    }}
    QListWidget::item:hover {{
        background-color: {p.surface_hover};
    }}
    QListWidget::item:selected {{
        background-color: {p.surface_hover};
        border: 1px solid {p.accent};
    }}
    QScrollBar:vertical {{
        background: transparent;
        width: 8px;
        margin: 4px 0;
    }}
    QScrollBar::handle:vertical {{
        background: #353b4f;
        border-radius: 4px;
        min-height: 24px;
    }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
        height: 0px;
    }}
    QSlider::groove:horizontal {{
        height: 6px;
        background: {p.surface_alt};
        border-radius: 3px;
    }}
    QSlider::sub-page:horizontal {{
        background: {p.accent};
        border-radius: 3px;
    }}
    QSlider::handle:horizontal {{
        width: 16px;
        height: 16px;
        margin: -5px 0;
        border-radius: 8px;
        background: {p.text};
    }}
    QProgressBar {{
        background-color: {p.surface_alt};
        border: none;
        border-radius: 3px;
        height: 6px;
    }}
    QProgressBar::chunk {{
        background-color: {p.accent};
        border-radius: 3px;
    }}
    QCheckBox {{
        spacing: 8px;
        color: {p.text};
    }}
    QCheckBox::indicator {{
        width: 18px;
        height: 18px;
        border-radius: 5px;
        border: 1px solid #485069;
        background: {p.surface_alt};
    }}
    QCheckBox::indicator:checked {{
        background: {p.accent};
        border-color: {p.accent};
    }}
    """
