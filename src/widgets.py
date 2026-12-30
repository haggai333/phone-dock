"""Reusable Phone Dock-inspired PyQt6 widgets."""
from __future__ import annotations

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from theme import Palette


def make_icon_badge(glyph: str, bg: str, size: int = 54, font_px: int = 24) -> QLabel:
    lbl = QLabel(glyph)
    lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
    lbl.setFixedSize(size, size)
    radius = max(12, size // 3)
    lbl.setStyleSheet(
        f"""
        QLabel {{
            background-color: {bg};
            color: #ffffff;
            border-radius: {radius}px;
            font-size: {font_px}px;
            font-weight: 700;
        }}
        """
    )
    return lbl


class CarTile(QPushButton):
    """Big rounded Phone Dock app tile with colored squircle icon badge."""

    def __init__(
        self,
        glyph: str,
        title: str,
        subtitle: str,
        color: str,
        object_name: str = "carTile",
        badge_size: int = 54,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName(object_name)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 14, 10, 12)
        lay.setSpacing(6)
        lay.setAlignment(Qt.AlignmentFlag.AlignCenter)

        badge = make_icon_badge(glyph, color, size=badge_size, font_px=int(badge_size * 0.44))
        badge.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        lay.addWidget(badge, alignment=Qt.AlignmentFlag.AlignCenter)

        t = QLabel(title)
        t.setAlignment(Qt.AlignmentFlag.AlignCenter)
        t.setStyleSheet("font-size: 13px; font-weight: 700; background: transparent;")
        t.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        lay.addWidget(t)

        if subtitle:
            s = QLabel(subtitle)
            s.setAlignment(Qt.AlignmentFlag.AlignCenter)
            s.setObjectName("muted")
            s.setStyleSheet("font-size: 11px; color: #98a0b3; background: transparent;")
            s.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            lay.addWidget(s)


class NowPlayingCard(QFrame):
    """Compact Phone Dock Now Playing widget (AVRCP controls + metadata)."""

    action = pyqtSignal(str)

    def __init__(self, palette: Palette, compact: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("card" if not compact else "cardSubtle")
        self._palette = palette

        root = QVBoxLayout(self)
        root.setContentsMargins(16 if not compact else 12, 14 if not compact else 10, 16 if not compact else 12, 14 if not compact else 10)
        root.setSpacing(10 if not compact else 6)

        top = QHBoxLayout()
        top.setSpacing(12)
        art_size = 44 if compact else 56
        self.art = make_icon_badge("󰎈", "#2b3245", size=art_size, font_px=20 if compact else 26)
        top.addWidget(self.art)

        meta = QVBoxLayout()
        meta.setSpacing(2)
        self.status_lbl = QLabel("BLUETOOTH MEDIA · STOPPED")
        self.status_lbl.setStyleSheet(
            f"font-size: 10px; font-weight: 700; letter-spacing: 0.8px; color: {palette.accent};"
        )
        self.title_lbl = QLabel("Nothing playing")
        self.title_lbl.setStyleSheet(
            f"font-size: {'13' if compact else '16'}px; font-weight: 700;"
        )
        self.artist_lbl = QLabel("Start audio on your phone")
        self.artist_lbl.setObjectName("muted")
        meta.addWidget(self.status_lbl)
        meta.addWidget(self.title_lbl)
        meta.addWidget(self.artist_lbl)
        top.addLayout(meta, stretch=1)
        root.addLayout(top)

        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(4 if compact else 6)
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        root.addWidget(self.progress)

        btns = QHBoxLayout()
        btns.setSpacing(10)
        btns.addStretch(1)

        prev_btn = QPushButton("󰒮")
        prev_btn.setObjectName("mediaBtn")
        prev_btn.setFixedSize(36 if compact else 44, 36 if compact else 44)
        prev_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        prev_btn.clicked.connect(lambda: self.action.emit("previous"))

        self.play_btn = QPushButton("󰐊")
        self.play_btn.setObjectName("mediaPlayBtn")
        self.play_btn.setFixedSize(42 if compact else 52, 42 if compact else 52)
        self.play_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.play_btn.clicked.connect(lambda: self.action.emit("playpause"))

        next_btn = QPushButton("󰒭")
        next_btn.setObjectName("mediaBtn")
        next_btn.setFixedSize(36 if compact else 44, 36 if compact else 44)
        next_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        next_btn.clicked.connect(lambda: self.action.emit("next"))

        btns.addWidget(prev_btn)
        btns.addWidget(self.play_btn)
        btns.addWidget(next_btn)
        btns.addStretch(1)
        root.addLayout(btns)

    def update_track(
        self,
        status: str,
        title: str,
        artist: str,
        album: str,
        pos_ms: int,
        dur_ms: int,
    ) -> None:
        playing = status == "playing"
        self.status_lbl.setText(
            f"NOW PLAYING · {status.upper()}" if title else f"BLUETOOTH MEDIA · {status.upper()}"
        )
        self.title_lbl.setText(title or "Nothing playing")
        sub_parts = [p for p in (artist, album) if p]
        self.artist_lbl.setText(" — ".join(sub_parts) if sub_parts else "Start music or video on your phone")
        self.play_btn.setText("󰏤" if playing else "󰐊")
        if dur_ms > 0:
            pct = max(0, min(100, int((pos_ms / dur_ms) * 100)))
            self.progress.setValue(pct)
        else:
            self.progress.setValue(0)
        bg = "#1f4b78" if playing else "#2b3245"
        self.art.setStyleSheet(
            f"QLabel {{ background-color: {bg}; color: #ffffff; border-radius: {self.art.width() // 3}px; font-size: {20 if self.art.width() < 50 else 26}px; font-weight: 700; }}"
        )


class DialPadWidget(QWidget):
    """Tactile Phone Dock phone keypad."""

    key_pressed = pyqtSignal(str)

    KEYS = [
        ("1", ""), ("2", "ABC"), ("3", "DEF"),
        ("4", "GHI"), ("5", "JKL"), ("6", "MNO"),
        ("7", "PQRS"), ("8", "TUV"), ("9", "WXYZ"),
        ("*", ""), ("0", "+"), ("#", ""),
    ]

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        grid = QGridLayout(self)
        grid.setSpacing(10)
        grid.setContentsMargins(0, 0, 0, 0)
        for idx, (digit, _letters) in enumerate(self.KEYS):
            btn = QPushButton(digit)
            btn.setObjectName("dialKey")
            btn.setFixedSize(72, 60)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _c=False, d=digit: self.key_pressed.emit(d))
            grid.addWidget(btn, idx // 3, idx % 3)
