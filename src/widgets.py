"""Reusable Phone Dock-inspired PyQt6 widgets."""
from __future__ import annotations

from PyQt6.QtCore import QPoint, QRect, QSize, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLayout,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)


class NowPlayingCard(QFrame):
    """Compact Phone Dock Now Playing widget (AVRCP controls + metadata)."""

    action = pyqtSignal(str)

    def __init__(self, compact: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("card" if not compact else "cardSubtle")

        root = QVBoxLayout(self)
        root.setContentsMargins(16 if not compact else 12, 14 if not compact else 10, 16 if not compact else 12, 14 if not compact else 10)
        root.setSpacing(10 if not compact else 6)

        top = QHBoxLayout()
        top.setSpacing(12)
        art_size = 44 if compact else 56
        self.art = QLabel("󰎈")
        self.art.setObjectName("art")
        self.art.setFixedSize(art_size, art_size)
        self.art.setAlignment(Qt.AlignmentFlag.AlignCenter)
        top.addWidget(self.art)

        meta = QVBoxLayout()
        meta.setSpacing(2)
        self.status_lbl = QLabel("Music")
        self.status_lbl.setObjectName("muted")
        self.title_lbl = QLabel("Nothing playing")
        self.title_lbl.setObjectName("strong")
        self.artist_lbl = QLabel("Start audio on your phone")
        self.artist_lbl.setObjectName("muted")
        meta.addWidget(self.status_lbl)
        self.title_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        meta.addWidget(self.title_lbl)
        self.artist_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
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
        self.status_lbl.setText({"playing": "Playing", "paused": "Paused"}.get(status, "Music"))
        self.title_lbl.setText(title or "Nothing playing")
        sub_parts = [p for p in (artist, album) if p]
        self.artist_lbl.setText(" — ".join(sub_parts) if sub_parts else "Start music or video on your phone")
        self.play_btn.setText("󰏤" if playing else "󰐊")
        if dur_ms > 0:
            pct = max(0, min(100, int((pos_ms / dur_ms) * 100)))
            self.progress.setValue(pct)
        else:
            self.progress.setValue(0)
        if self.art.property("playing") != playing:
            self.art.setProperty("playing", playing)
            self.art.style().unpolish(self.art)
            self.art.style().polish(self.art)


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
        grid.setSpacing(6)
        grid.setContentsMargins(0, 0, 0, 0)
        for idx, (digit, _letters) in enumerate(self.KEYS):
            btn = QPushButton(digit)
            btn.setObjectName("dialKey")
            btn.setMinimumSize(44, 40)
            btn.setMaximumHeight(64)
            btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _c=False, d=digit: self.key_pressed.emit(d))
            grid.addWidget(btn, idx // 3, idx % 3)


class FlowLayout(QLayout):
    """Lays widgets out in a row and wraps them, like CSS flex-wrap."""

    def __init__(self, spacing: int = 6) -> None:
        super().__init__()
        self._items: list = []
        self.setSpacing(spacing)
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, i: int):
        return self._items[i] if 0 <= i < len(self._items) else None

    def takeAt(self, i: int):
        return self._items.pop(i) if 0 <= i < len(self._items) else None

    def expandingDirections(self):
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._arrange(QRect(0, 0, width, 0), apply=False)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._arrange(rect, apply=True)

    def sizeHint(self) -> QSize:
        w = sum(i.sizeHint().width() + self.spacing() for i in self._items)
        return QSize(max(0, w - self.spacing()), self.minimumSize().height())

    def minimumSize(self) -> QSize:
        size = QSize()
        for i in self._items:
            size = size.expandedTo(i.minimumSize())
        return size

    def _arrange(self, rect: QRect, apply: bool) -> int:
        x, y, row = rect.x(), rect.y(), 0
        for i in self._items:
            hint = i.sizeHint()
            w = min(hint.width(), rect.width())
            if x > rect.x() and x + w > rect.x() + rect.width():
                x, y, row = rect.x(), y + row + self.spacing(), 0
            if apply:
                i.setGeometry(QRect(QPoint(x, y), QSize(w, hint.height())))
            x += w + self.spacing()
            row = max(row, hint.height())
        return y + row - rect.y()
