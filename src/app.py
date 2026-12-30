"""Phone Dock-style Bluetooth Phone Dashboard & Bar Quick-Dock (PyQt6)."""
from __future__ import annotations

import datetime as dt
import json
import os
import socket
import sys
import threading
from pathlib import Path

from PyQt6.QtCore import Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtGui import QCursor, QGuiApplication
from PyQt6.QtWidgets import (
    QApplication,
    QBoxLayout,
    QCheckBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QStackedWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

sys.path.insert(0, str(Path(__file__).resolve().parent))

import backend
import notifications
from theme import Palette, build_stylesheet, get_palette
from widgets import DialPadWidget, FlowLayout, NowPlayingCard


TAB_NAMES = ["home", "dialer", "contacts", "recents", "messages", "alerts", "media", "device"]


class Worker(QThread):
    done = pyqtSignal(object)

    def __init__(self, fn, *args, **kwargs) -> None:
        super().__init__()
        self._fn = fn
        self._args = args
        self._kwargs = kwargs

    def run(self) -> None:
        try:
            res = self._fn(*self._args, **self._kwargs)
        except Exception as exc:
            res = (False, str(exc))
        self.done.emit(res)


class StatusBanner(QFrame):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("statusBanner")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 8, 12, 8)
        self.lbl = QLabel("")
        self.lbl.setWordWrap(True)
        lay.addWidget(self.lbl, stretch=1)
        self.hide()

    def show_msg(self, text: str, ok: bool = False) -> None:
        self.setObjectName("statusBannerOk" if ok else "statusBanner")
        self.style().unpolish(self)
        self.style().polish(self)
        self.lbl.setText(text)
        self.show()


def _call_glyph(kind: str) -> str:
    if kind == "MISSED":
        return "󰄠"
    if kind == "RECEIVED":
        return "󰏷"
    if kind == "DIALED":
        return "󰏸"
    return "󰏲"


class DashboardWindow(QMainWindow):
    ipc_command = pyqtSignal(str)

    def __init__(self, initial_tab: str = "home") -> None:
        super().__init__()
        self.palette = get_palette()
        self.setWindowTitle("Phone Dock")
        self.resize(980, 620)
        self.setMinimumSize(300, 240)

        self._phone: backend.PhoneDevice | None = None
        self._workers: list[Worker] = []
        self._contacts = backend.load_cached_contacts()
        self._calls = backend.load_cached_calls()
        self._messages = backend.load_cached_messages()
        self._syncing_contacts = False
        self._syncing_calls = False
        self._syncing_msgs = False
        self._polling_state = False
        self._last_paired_sig: tuple = ()
        self._mtimes: dict = {}
        self._nav_buttons: dict[str, QPushButton] = {}
        self._link_btns: list[tuple[str, QPushButton]] = []
        self._audio_btns: list[QPushButton] = []
        self._columns: list[QBoxLayout] = []  # side by side when wide, stacked when narrow
        self._link_busy = False

        root = QWidget()
        root.setObjectName("rootBg")
        self.setCentralWidget(root)
        outer = QHBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self.sidebar = self._build_sidebar()
        self._compact = False
        outer.addWidget(self.sidebar)

        self.stack = QStackedWidget()
        outer.addWidget(self.stack, stretch=1)

        self._build_home_page()
        self._build_dialer_page()
        self._build_contacts_page()
        self._build_recents_page()
        self._build_messages_page()
        self._build_alerts_page()
        self._build_media_page()
        self._build_device_page()

        self.ipc_command.connect(self._handle_ipc)
        self._start_ipc_server()

        self.switch_tab(initial_tab if initial_tab in TAB_NAMES else "home")
        self._refresh_state()

        # Populate from cache immediately
        self._render_contacts()
        self._render_calls()
        self._render_messages()
        self._render_home_peeks()

        # Live clock tick every 1s (instant, local); Phone state polled in background thread
        self._clock_timer = QTimer(self)
        self._clock_timer.timeout.connect(self._tick_clock)
        self._clock_timer.start(1000)
        self._tick_clock()

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._refresh_state)
        self._timer.start(2500)

        # Auto-sync PBAP once right after open if a phone is connected
        QTimer.singleShot(500, self._auto_sync_pbap)

    # ---------------- Sidebar ----------------

    def _build_sidebar(self) -> QFrame:
        bar = QFrame()
        bar.setObjectName("sidebar")
        bar.setFixedWidth(184)
        lay = QVBoxLayout(bar)
        lay.setContentsMargins(0, 16, 0, 14)
        lay.setSpacing(1)

        self.side_name = QLabel("No phone")
        self.side_name.setObjectName("strong")
        self.side_name.setContentsMargins(17, 0, 10, 0)
        lay.addWidget(self.side_name)
        self.side_batt = QLabel("")
        self.side_batt.setObjectName("muted")
        self.side_batt.setContentsMargins(17, 0, 10, 12)
        lay.addWidget(self.side_batt)

        for key, glyph, label in (
            ("home", "󰋜", "Overview"),
            ("dialer", "󰏲", "Phone"),
            ("messages", "󰍡", "Messages"),
            ("alerts", "󰂚", "Notifications"),
            ("contacts", "󰀄", "Contacts"),
            ("recents", "󰋚", "Recents"),
            ("media", "󰎈", "Music"),
        ):
            lay.addWidget(self._nav(key, glyph, label))
        lay.addStretch(1)
        lay.addWidget(self._nav("device", "󰒓", "Settings"))
        return bar

    def _add_page(self, page: QWidget) -> None:
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.Shape.NoFrame)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        page.setObjectName("rootBg")
        area.setWidget(page)
        self.stack.addWidget(area)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._reflow()

    def _reflow(self) -> None:
        compact = self.width() < 760
        if compact != self._compact:
            self._compact = compact
            self.sidebar.setFixedWidth(48 if compact else 184)
            self.side_name.setVisible(not compact)
            self.side_batt.setVisible(not compact)
            for btn in self._nav_buttons.values():
                glyph, label = btn.property("glyph"), btn.property("label")
                btn.setText(glyph if compact else f"{glyph}  {label}")
                btn.setToolTip(label if compact else "")
        wide = self.width() - self.sidebar.width() >= 620
        want = QBoxLayout.Direction.LeftToRight if wide else QBoxLayout.Direction.TopToBottom
        for lay in self._columns:
            if lay.direction() != want:
                lay.setDirection(want)
        margin = 20 if wide else 10
        for i in range(self.stack.count()):
            self.stack.widget(i).widget().layout().setContentsMargins(margin, 14, margin, 14)

    def _nav(self, key: str, glyph: str, label: str) -> QPushButton:
        btn = QPushButton(f"{glyph}  {label}")
        btn.setObjectName("navBtn")
        btn.setProperty("glyph", glyph)
        btn.setProperty("label", label)
        btn.setMinimumHeight(28)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.clicked.connect(lambda _c=False: self.switch_tab(key))
        self._nav_buttons[key] = btn
        return btn

    # ---------------- Overview ----------------

    def _peek_card(self, title: str, tab: str) -> tuple[QFrame, QListWidget]:
        card = QFrame()
        card.setObjectName("card")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(14, 10, 14, 8)
        lay.setSpacing(4)
        head = QHBoxLayout()
        t = QLabel(title)
        t.setObjectName("cardTitle")
        head.addWidget(t)
        head.addStretch(1)
        more = QPushButton("All")
        more.setObjectName("actionBtn")
        more.setCursor(Qt.CursorShape.PointingHandCursor)
        more.clicked.connect(lambda: self.switch_tab(tab))
        head.addWidget(more)
        lay.addLayout(head)
        lst = QListWidget()
        lst.setMinimumHeight(96)
        lst.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        lst.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        lst.itemClicked.connect(lambda _i: self.switch_tab(tab))
        lay.addWidget(lst, stretch=1)
        return card, lst

    def _audio_button(self) -> QPushButton:
        b = QPushButton("󰓃  Wi-Fi audio")
        b.setObjectName("linkBtn")
        b.setToolTip("Play the phone's sound here without Bluetooth. Phone calls are not included")
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        b.clicked.connect(self._toggle_wifi_audio)
        self._audio_btns.append(b)
        return b

    def _show_audio(self, on: bool) -> None:
        for b in self._audio_btns:
            if bool(b.property("active")) != on:
                b.setProperty("active", on)
                b.style().unpolish(b)
                b.style().polish(b)

    def _toggle_wifi_audio(self) -> None:
        stop = backend.wifi_audio_wanted()
        for b in self._audio_btns:
            b.setEnabled(False)

        def _done(res):
            for b in self._audio_btns:
                b.setEnabled(True)
            for ban in (self.home_banner, self.dev_banner):
                ban.show_msg(res[1], ok=res[0])
            self._show_audio(backend.wifi_audio_wanted())

        self._spawn(backend.wifi_audio_stop if stop else backend.wifi_audio_start, _done)

    def _link_buttons(self) -> FlowLayout:
        row = FlowLayout()
        for mode, text, tip in (
            ("bluetooth", "󰂯  Bluetooth", "Works anywhere, slowest"),
            ("wifi", "󰖩  Same Wi-Fi", "Encrypted, fast, no mobile data. Both devices must be on one network"),
            ("hotspot", "󰐻  Phone hotspot", "Fast. This computer joins the phone and uses its mobile data"),
        ):
            b = QPushButton(text)
            b.setObjectName("linkBtn")
            b.setToolTip(tip)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _c=False, m=mode: self._set_link(m))
            self._link_btns.append((mode, b))
            row.addWidget(b)
        return row

    def _build_home_page(self) -> None:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(20, 16, 20, 16)
        lay.setSpacing(12)

        self.home_banner = StatusBanner()
        lay.addWidget(self.home_banner)

        link = self._link_buttons()
        mirror = QPushButton("󰍹  Mirror screen")
        mirror.setObjectName("primaryBtn")
        mirror.setCursor(Qt.CursorShape.PointingHandCursor)
        mirror.clicked.connect(self._launch_scrcpy)
        link.addWidget(mirror)
        link.addWidget(self._audio_button())
        lay.addLayout(link)

        self.home_media = NowPlayingCard()
        self.home_media.action.connect(self._on_media_action)
        lay.addWidget(self.home_media)

        cols = QHBoxLayout()
        self._columns.append(cols)
        cols.setSpacing(12)
        card, self.peek_msgs = self._peek_card("Messages", "messages")
        cols.addWidget(card, stretch=1)
        right = QVBoxLayout()
        right.setSpacing(12)
        card, self.peek_alerts = self._peek_card("Notifications", "alerts")
        right.addWidget(card, stretch=1)
        card, self.peek_calls = self._peek_card("Recent calls", "recents")
        right.addWidget(card, stretch=1)
        cols.addLayout(right, stretch=1)
        lay.addLayout(cols, stretch=1)
        self._add_page(page)

    # ---------------- Dialer Page ----------------

    def _build_dialer_page(self) -> None:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(12)

        hdr = QHBoxLayout()
        t = QLabel("Phone")
        t.setObjectName("sectionTitle")
        hdr.addWidget(t)
        hdr.addStretch(1)
        self.dial_backend_pill = QLabel("")
        self.dial_backend_pill.setObjectName("pill")
        hdr.addWidget(self.dial_backend_pill)
        lay.addLayout(hdr)

        self.dial_banner = StatusBanner()
        lay.addWidget(self.dial_banner)

        center = QHBoxLayout()
        self._columns.append(center)
        center.setSpacing(24)

        pad_card = QFrame()
        pad_card.setObjectName("card")
        pl = QVBoxLayout(pad_card)
        pl.setContentsMargins(20, 18, 20, 18)
        pl.setSpacing(12)

        disp_row = QHBoxLayout()
        self.dial_input = QLineEdit()
        self.dial_input.setMinimumWidth(60)
        self.dial_input.setObjectName("dialDisplay")
        self.dial_input.setPlaceholderText("Enter number")
        self.dial_input.setAlignment(Qt.AlignmentFlag.AlignCenter)
        disp_row.addWidget(self.dial_input, stretch=1)
        bk = QPushButton("󰁮")
        bk.setObjectName("actionBtn")
        bk.setFixedSize(48, 48)
        bk.clicked.connect(lambda: self.dial_input.setText(self.dial_input.text()[:-1]))
        disp_row.addWidget(bk)
        pl.addLayout(disp_row)

        pad = DialPadWidget()
        pad.key_pressed.connect(lambda d: self.dial_input.setText(self.dial_input.text() + d))
        pl.addWidget(pad, stretch=1)

        call_row = QHBoxLayout()
        call_row.setSpacing(6)
        ans_btn = QPushButton("Answer")
        ans_btn.setObjectName("actionBtn")
        ans_btn.setStyleSheet("padding: 0;")
        ans_btn.setFixedHeight(48)
        ans_btn.setMinimumWidth(44)
        ans_btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        ans_btn.clicked.connect(self._on_answer)
        call_btn = QPushButton("󰏲")
        call_btn.setObjectName("callBtn")
        call_btn.setFixedHeight(48)
        call_btn.setMinimumWidth(44)
        call_btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        call_btn.setToolTip("Call")
        call_btn.clicked.connect(lambda: self._on_call(self.dial_input.text()))
        end_btn = QPushButton("󰏵")
        end_btn.setObjectName("hangupBtn")
        end_btn.setFixedHeight(48)
        end_btn.setMinimumWidth(44)
        end_btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        end_btn.setToolTip("Hang Up")
        end_btn.clicked.connect(self._on_hangup)
        call_row.addWidget(ans_btn)
        call_row.addWidget(call_btn)
        call_row.addWidget(end_btn)
        pl.addLayout(call_row)
        center.addWidget(pad_card, stretch=1)

        quick_card = QFrame()
        quick_card.setObjectName("card")
        ql = QVBoxLayout(quick_card)
        ql.setContentsMargins(18, 16, 18, 16)
        ql.setSpacing(10)
        qt = QLabel("Recent")
        qt.setObjectName("cardTitle")
        ql.addWidget(qt)
        self.dial_recents = QListWidget()
        self.dial_recents.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.dial_recents.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.dial_recents.setMinimumHeight(130)
        self.dial_recents.setMinimumWidth(60)
        self.dial_recents.itemDoubleClicked.connect(self._dial_from_item)
        ql.addWidget(self.dial_recents, stretch=1)
        hint = QLabel("Double-click to dial.")
        hint.setObjectName("muted")
        ql.addWidget(hint)
        center.addWidget(quick_card, stretch=1)

        lay.addLayout(center, stretch=1)
        self._add_page(page)

    # ---------------- Contacts Page ----------------

    def _build_contacts_page(self) -> None:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(12)

        hdr = QHBoxLayout()
        t = QLabel("Contacts")
        t.setObjectName("sectionTitle")
        hdr.addWidget(t)
        hdr.addStretch(1)
        sync_btn = QPushButton("󰑐  Sync")
        sync_btn.setObjectName("primaryBtn")
        sync_btn.clicked.connect(lambda: self._sync_pbap("pb"))
        hdr.addWidget(sync_btn)
        lay.addLayout(hdr)

        self.contacts_banner = StatusBanner()
        lay.addWidget(self.contacts_banner)

        self.contact_search = QLineEdit()
        self.contact_search.setPlaceholderText("Search contacts by name or number...")
        self.contact_search.textChanged.connect(self._render_contacts)
        lay.addWidget(self.contact_search)

        self.contacts_list = QListWidget()
        self.contacts_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.contacts_list.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.contacts_list.setMinimumHeight(120)
        self.contacts_list.setMinimumWidth(60)
        self.contacts_list.itemDoubleClicked.connect(self._call_from_contact_item)
        lay.addWidget(self.contacts_list, stretch=1)

        foot = QHBoxLayout()
        self.contacts_count = QLabel("")
        self.contacts_count.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.contacts_count.setObjectName("muted")
        foot.addWidget(self.contacts_count, stretch=1)
        call_sel = QPushButton("󰏲  Dial")
        call_sel.setObjectName("actionBtn")
        call_sel.clicked.connect(
            lambda: self._call_from_contact_item(self.contacts_list.currentItem())
        )
        foot.addWidget(call_sel)
        lay.addLayout(foot)

        self._add_page(page)

    # ---------------- Recents Page ----------------

    def _build_recents_page(self) -> None:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(12)

        hdr = QHBoxLayout()
        t = QLabel("Recent calls")
        t.setObjectName("sectionTitle")
        hdr.addWidget(t)
        hdr.addStretch(1)
        sync_btn = QPushButton("󰑐  Sync")
        sync_btn.setObjectName("primaryBtn")
        sync_btn.clicked.connect(lambda: self._sync_pbap("cch"))
        hdr.addWidget(sync_btn)
        lay.addLayout(hdr)

        self.recents_banner = StatusBanner()
        lay.addWidget(self.recents_banner)

        self.recents_list = QListWidget()
        self.recents_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.recents_list.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.recents_list.setMinimumHeight(120)
        self.recents_list.setMinimumWidth(60)
        self.recents_list.itemDoubleClicked.connect(self._dial_from_item)
        lay.addWidget(self.recents_list, stretch=1)

        foot = QHBoxLayout()
        self.recents_count = QLabel("")
        self.recents_count.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.recents_count.setObjectName("muted")
        foot.addWidget(self.recents_count, stretch=1)
        send_btn = QPushButton("󰏲  Dial")
        send_btn.setObjectName("actionBtn")
        send_btn.clicked.connect(lambda: self._dial_from_item(self.recents_list.currentItem()))
        foot.addWidget(send_btn)
        lay.addLayout(foot)

        self._add_page(page)

    # ---------------- Messages Page ----------------

    def _build_messages_page(self) -> None:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(12)

        hdr = QHBoxLayout()
        t = QLabel("Messages")
        t.setObjectName("sectionTitle")
        hdr.addWidget(t)
        hdr.addStretch(1)
        sync_btn = QPushButton("󰑐  Sync")
        sync_btn.setObjectName("primaryBtn")
        sync_btn.clicked.connect(self._sync_messages)
        hdr.addWidget(sync_btn)
        lay.addLayout(hdr)

        self.msgs_banner = StatusBanner()
        lay.addWidget(self.msgs_banner)

        split = QHBoxLayout()
        self._columns.append(split)
        split.setSpacing(14)

        self.msgs_list = QListWidget()
        self.msgs_list.setMinimumHeight(170)
        self.msgs_list.setMinimumWidth(60)
        self.msgs_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.msgs_list.currentItemChanged.connect(self._show_selected_message)
        split.addWidget(self.msgs_list, stretch=3)

        right = QFrame()
        right.setObjectName("card")
        rl = QVBoxLayout(right)
        rl.setContentsMargins(16, 14, 16, 14)
        rl.setSpacing(10)

        self.msg_view_hdr = QLabel("Select a message or compose below")
        self.msg_view_hdr.setWordWrap(True)
        self.msg_view_hdr.setObjectName("cardTitle")
        rl.addWidget(self.msg_view_hdr)

        self.msg_view_body = QLabel("")
        self.msg_view_body.setWordWrap(True)
        self.msg_view_body.setAlignment(Qt.AlignmentFlag.AlignTop)
        rl.addWidget(self.msg_view_body, stretch=1)

        sep = QFrame()
        sep.setObjectName("rule")
        rl.addWidget(sep)

        comp_lbl = QLabel("Reply or new message")
        comp_lbl.setObjectName("cardTitle")
        rl.addWidget(comp_lbl)

        self.msg_to = QLineEdit()
        self.msg_to.setPlaceholderText("Recipient phone number (+251...)")
        rl.addWidget(self.msg_to)

        self.msg_text = QTextEdit()
        self.msg_text.setPlaceholderText("Type your message...")
        self.msg_text.setFixedHeight(80)
        rl.addWidget(self.msg_text)

        send_btn = QPushButton("󰒊  Send SMS")
        send_btn.setObjectName("primaryBtn")
        send_btn.clicked.connect(self._send_sms)
        rl.addWidget(send_btn)

        split.addWidget(right, stretch=2)
        lay.addLayout(split, stretch=1)
        self._add_page(page)

    # ---------------- Media Page ----------------

    def _build_media_page(self) -> None:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(24, 24, 24, 24)
        lay.setSpacing(18)

        t = QLabel("Music")
        t.setObjectName("sectionTitle")
        lay.addWidget(t)

        self.full_media = NowPlayingCard()
        self.full_media.action.connect(self._on_media_action)
        lay.addWidget(self.full_media)

        vol_card = QFrame()
        vol_card.setObjectName("card")
        vl = QVBoxLayout(vol_card)
        vl.setContentsMargins(20, 16, 20, 16)
        vl.setSpacing(10)
        vh = QHBoxLayout()
        vt = QLabel("Computer volume")
        vt.setObjectName("cardTitle")
        self.vol_lbl = QLabel(f"{backend.get_volume()}%")
        self.vol_lbl.setObjectName("pill")
        vh.addWidget(vt)
        vh.addStretch(1)
        vh.addWidget(self.vol_lbl)
        vl.addLayout(vh)

        self.vol_slider = QSlider(Qt.Orientation.Horizontal)
        self.vol_slider.setRange(0, 100)
        self.vol_slider.setValue(backend.get_volume())
        self.vol_slider.valueChanged.connect(self._on_vol_changed)
        vl.addWidget(self.vol_slider)
        lay.addWidget(vol_card)

        lay.addStretch(1)
        self._add_page(page)

    # ---------------- Device Page ----------------

    def _build_device_page(self) -> None:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(14)

        t = QLabel("Settings")
        t.setObjectName("sectionTitle")
        lay.addWidget(t)

        self.dev_banner = StatusBanner()
        lay.addWidget(self.dev_banner)

        info_card = QFrame()
        info_card.setObjectName("card")
        il = QVBoxLayout(info_card)
        il.setContentsMargins(14, 14, 14, 14)
        il.setSpacing(8)
        self.dev_name_lbl = QLabel("No connected phone")
        self.dev_name_lbl.setObjectName("strong")
        self.dev_meta_lbl = QLabel("")
        self.dev_meta_lbl.setWordWrap(True)
        self.dev_meta_lbl.setObjectName("muted")
        self.dev_profiles_lbl = QLabel("")
        self.dev_profiles_lbl.setWordWrap(True)
        self.dev_profiles_lbl.setObjectName("muted")
        il.addWidget(self.dev_name_lbl)
        il.addWidget(self.dev_meta_lbl)
        il.addWidget(self.dev_profiles_lbl)

        btns = FlowLayout()
        rc_audio = QPushButton("󰋋  Reconnect audio")
        rc_audio.setObjectName("actionBtn")
        rc_audio.clicked.connect(self._reconnect_audio)
        disc = QPushButton("󰂲  Disconnect")
        disc.setObjectName("actionBtn")
        disc.clicked.connect(self._toggle_disconnect)
        mirror = QPushButton("󰍹  Mirror screen")
        mirror.setObjectName("actionBtn")
        mirror.clicked.connect(self._launch_scrcpy)
        btns.addWidget(rc_audio)
        btns.addWidget(self._audio_button())
        btns.addWidget(disc)
        btns.addWidget(mirror)
        il.addLayout(btns)
        cb = QLabel("Connect by")
        cb.setObjectName("muted")
        il.addWidget(cb)
        il.addLayout(self._link_buttons())
        lay.addWidget(info_card)

        call_card = QFrame()
        call_card.setObjectName("card")
        cl = QVBoxLayout(call_card)
        cl.setContentsMargins(14, 14, 14, 14)
        cl.setSpacing(8)
        ct = QLabel("Phone link")
        ct.setObjectName("cardTitle")
        cl.addWidget(ct)
        cd = QLabel(
            "Calls, notifications, mirroring and the hotspot use Android's debugging link, "
            "which you approve once on the phone. Contacts, messages and music use Bluetooth."
        )
        cd.setWordWrap(True)
        cd.setObjectName("muted")
        cl.addWidget(cd)
        cfg = backend.load_config()
        self.adb_chk = QCheckBox("Allow calls from here")
        self.adb_chk.setChecked(bool(cfg.get("allow_adb_calls", False)))
        self.adb_chk.stateChanged.connect(self._save_adb_pref)
        cl.addWidget(self.adb_chk)
        self.notif_chk = QCheckBox("Show notifications")
        self.notif_chk.setChecked(bool(cfg.get("mirror_notifications", True)))
        self.notif_chk.stateChanged.connect(self._save_notif_pref)
        cl.addWidget(self.notif_chk)
        self.keep_chk = QCheckBox("Keep tethering on")
        self.keep_chk.setToolTip("Turns Bluetooth back on if it is switched off. Lasts until the phone restarts.")
        self.keep_chk.setChecked(bool(cfg.get("keepalive", False)))
        self.keep_chk.clicked.connect(self._toggle_keepalive)
        cl.addWidget(self.keep_chk)
        self.dev_call_status = QLabel("")
        self.dev_call_status.setWordWrap(True)
        self.dev_call_status.setObjectName("muted")
        cl.addWidget(self.dev_call_status)
        lay.addWidget(call_card)

        paired_card = QFrame()
        paired_card.setObjectName("card")
        pl = QVBoxLayout(paired_card)
        pl.setContentsMargins(18, 14, 18, 14)
        pt = QLabel("Paired Phones")
        pt.setObjectName("cardTitle")
        pl.addWidget(pt)
        self.paired_list = QListWidget()
        self.paired_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.paired_list.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.paired_list.setMinimumHeight(60)
        self.paired_list.setMinimumWidth(60)
        pl.addWidget(self.paired_list, stretch=1)
        lay.addWidget(paired_card, stretch=1)

        self._add_page(page)

    # ---------------- Actions & Workers ----------------

    def _spawn(self, fn, cb, *args, **kwargs) -> None:
        w = Worker(fn, *args, **kwargs)
        self._workers.append(w)

        def _finish(res):
            if w in self._workers:
                self._workers.remove(w)
            cb(res)

        w.done.connect(_finish)
        w.start()

    def switch_tab(self, name: str) -> None:
        if name not in TAB_NAMES:
            name = "home"
        self.stack.setCurrentIndex(TAB_NAMES.index(name))
        for k, btn in self._nav_buttons.items():
            btn.setProperty("active", k == name)
            btn.style().unpolish(btn)
            btn.style().polish(btn)

    def _tick_clock(self) -> None:
        self._poll_files()

    def _fetch_state_snapshot(self) -> tuple:
        return backend.list_phones(connected_only=False), backend.call_backend_info(), backend.link_mode(), get_palette()

    def _refresh_state(self) -> None:
        if self._polling_state:
            return
        self._polling_state = True
        self._spawn(self._fetch_state_snapshot, self._apply_state_snapshot)

    def _apply_state_snapshot(self, res) -> None:
        self._polling_state = False
        if not isinstance(res, tuple) or len(res) != 4 or not isinstance(res[0], list):
            return
        phones, (_mode, call_label), link, palette = res
        if palette != self.palette:  # the desktop theme was switched
            self.palette = palette
            QApplication.instance().setStyleSheet(build_stylesheet(palette))
        if not self._link_busy:
            self._show_link(link)
        self._show_audio(backend.wifi_audio_wanted())
        active = next((p for p in phones if p.connected), None)
        self._phone = active

        if active:
            batt = f"{active.battery}%" if active.battery is not None else "--"
            self.side_name.setText(active.name)
            self.side_batt.setText(f"󰁹 {batt}  Connected" if active.battery is not None else "Connected")
            prof = " · ".join(active.profiles) if active.profiles else "Connected"
            self.home_media.update_track(
                active.media_status,
                active.track_title,
                active.track_artist,
                active.track_album,
                active.track_position_ms,
                active.track_duration_ms,
            )
            self.full_media.update_track(
                active.media_status,
                active.track_title,
                active.track_artist,
                active.track_album,
                active.track_position_ms,
                active.track_duration_ms,
            )
            self.dev_name_lbl.setText(f"󰄜  {active.name}")
            self.dev_meta_lbl.setText(
                f"Address: {active.address}   |   Battery: {batt}   |   PAN: {'on' if active.pan_connected else 'off'}"
            )
            self.dev_profiles_lbl.setText("Active profiles: " + (prof or "none"))
        else:
            self.side_name.setText("No phone")
            self.side_batt.setText("Not connected")
            self.home_media.update_track("stopped", "", "", "", 0, 0)
            self.full_media.update_track("stopped", "", "", "", 0, 0)
            self.dev_name_lbl.setText("No connected phone")
            self.dev_meta_lbl.setText("Connect a paired phone from Bluetooth settings.")
            self.dev_profiles_lbl.setText("")

        self.dial_backend_pill.setText(call_label)
        self.dev_call_status.setText(f"Status: {call_label}")
        sig = tuple((p.address, p.name, p.connected, p.battery) for p in phones)
        if sig != self._last_paired_sig:
            self._last_paired_sig = sig
            self.paired_list.clear()
            for p in phones:
                st = "Connected" if p.connected else "Disconnected"
                b = f" · {p.battery}%" if p.battery is not None else ""
                it = QListWidgetItem(f"{'󰄜' if p.connected else '󰂲'}  {p.name} ({p.address}) — {st}{b}")
                self.paired_list.addItem(it)

    def _auto_sync_pbap(self) -> None:
        if self._phone and not self._calls:
            self._sync_pbap("cch")
        if self._phone and not self._contacts:
            self._sync_pbap("pb")

    def _sync_pbap(self, kind: str) -> None:
        if not self._phone:
            banner = self.contacts_banner if kind == "pb" else self.recents_banner
            banner.show_msg("Connect a phone over Bluetooth first.", ok=False)
            return
        if kind == "pb" and self._syncing_contacts:
            return
        if kind == "cch" and self._syncing_calls:
            return
        if kind == "pb":
            self._syncing_contacts = True
            self.contacts_banner.show_msg("Syncing contacts...", ok=True)
        else:
            self._syncing_calls = True
            self.recents_banner.show_msg("Syncing calls...", ok=True)

        addr = self._phone.address

        def _done(res):
            ok, msg, _path = res
            if kind == "pb":
                self._syncing_contacts = False
                self._contacts = backend.load_cached_contacts()
                self._render_contacts()
                self.contacts_banner.show_msg(msg, ok=ok)
            else:
                self._syncing_calls = False
                self._calls = backend.load_cached_calls()
                self._render_calls()
                self._render_home_peeks()
                self.recents_banner.show_msg(msg, ok=ok)

        self._spawn(backend.sync_pbap, _done, addr, kind)

    def _sync_messages(self) -> None:
        if not self._phone:
            self.msgs_banner.show_msg("Connect a phone over Bluetooth first.", ok=False)
            return
        if self._syncing_msgs:
            return
        self._syncing_msgs = True
        self.msgs_banner.show_msg(
            "Syncing messages. If your phone asks for access, tap Allow...",
            ok=True,
        )
        addr = self._phone.address

        def _done(res):
            self._syncing_msgs = False
            ok, msg, msgs = res
            self._messages = msgs
            self._render_messages()
            self.msgs_banner.show_msg(msg, ok=ok)

        self._spawn(backend.sync_map_messages, _done, addr)

    def _render_contacts(self) -> None:
        q = self.contact_search.text().strip().lower()
        self.contacts_list.clear()
        shown = 0
        for c in sorted(self._contacts, key=lambda c: not any(ch.isalpha() for ch in c.name)):
            if q and q not in c.name.lower() and not any(q in ph for ph in c.phones):
                continue
            shown += 1
            it = QListWidgetItem(f"󰀄  {c.name}    {', '.join(c.phones)}" if any(ch.isalpha() for ch in c.name) else f"󰀄  {c.name}")
            it.setData(Qt.ItemDataRole.UserRole, c.phones[0])
            self.contacts_list.addItem(it)
        self.contacts_count.setText(f"{shown} of {len(self._contacts)} contacts")

    def _render_calls(self) -> None:
        self.recents_list.clear()
        self.dial_recents.clear()
        for e in self._calls:
            glyph = _call_glyph(e.kind)
            label = e.name or e.number
            sub = f"{e.number}  ·  {e.timestamp}" if e.name else e.timestamp
            text = f"{glyph}  {label}    ({e.kind.title()})  —  {sub}"
            it = QListWidgetItem(text)
            it.setData(Qt.ItemDataRole.UserRole, e.number)
            self.recents_list.addItem(it)
            if self.dial_recents.count() < 25:
                it2 = QListWidgetItem(f"{glyph}  {label}  ·  {e.timestamp}")
                it2.setData(Qt.ItemDataRole.UserRole, e.number)
                self.dial_recents.addItem(it2)
        self.recents_count.setText(f"{len(self._calls)} recent calls")

    def _render_home_peeks(self) -> None:
        def fill(lst, rows, empty):
            lst.clear()
            lst.addItems(rows or [empty])

        def who(m):
            return backend.lookup_contact_name(m.sender, self._contacts) or m.sender_name or m.sender or "Unknown"

        fill(self.peek_msgs, [f"{who(m)}  {m.timestamp[-5:]}\n{' '.join((m.body or m.subject).split())[:80]}" for m in self._messages[:8]], "No messages yet")
        fill(self.peek_calls, [f"{_call_glyph(e.kind)}  {e.name or e.number}  {e.timestamp}" for e in self._calls[:6]], "No calls yet")
        fill(self.peek_alerts, [f"{n.app}  {n.title}\n{' '.join(n.text.split())[:80]}".rstrip() for n in notifications.load()[:5]], "Nothing new")

    def _render_messages(self) -> None:
        cur = self.msgs_list.currentItem()
        keep = cur.data(Qt.ItemDataRole.UserRole).handle if cur else None
        self.msgs_list.blockSignals(True)
        self.msgs_list.clear()
        for m in self._messages:
            title = backend.lookup_contact_name(m.sender, self._contacts) or m.sender_name or m.sender or "Unknown"
            snippet = " ".join((m.body or m.subject).split())[:60]
            it = QListWidgetItem(f"{'' if m.read else '● '}{title}  ·  {m.timestamp}\n{snippet}")
            it.setData(Qt.ItemDataRole.UserRole, m)
            self.msgs_list.addItem(it)
            if m.handle == keep:
                self.msgs_list.setCurrentItem(it)
        self.msgs_list.blockSignals(False)

    def _show_selected_message(self, cur: QListWidgetItem | None) -> None:
        if not cur:
            return
        m = cur.data(Qt.ItemDataRole.UserRole)
        if not m:
            return
        self.msg_view_hdr.setText(f"{m.sender_name or m.sender}  ·  {m.timestamp}")
        self.msg_view_body.setText(m.body or m.subject or "(empty message)")
        if m.sender and not self.msg_text.toPlainText().strip():
            self.msg_to.setText(m.sender)

    def _send_sms(self) -> None:
        if not self._phone:
            self.msgs_banner.show_msg("No phone connected.", ok=False)
            return
        to = self.msg_to.text().strip()
        body = self.msg_text.toPlainText().strip()
        if not to or not body:
            self.msgs_banner.show_msg("Enter both a recipient and message text.", ok=False)
            return
        self.msgs_banner.show_msg("Sending...", ok=True)
        addr = self._phone.address

        def _done(res):
            ok, msg = res
            self.msgs_banner.show_msg(msg, ok=ok)
            if ok:
                self.msg_text.clear()

        self._spawn(backend.send_sms_map, _done, addr, to, body)

    def _on_media_action(self, act: str) -> None:
        path = self._phone.path if self._phone else None
        self._spawn(backend.media_action, lambda _r: self._refresh_state(), act, path)

    def _on_vol_changed(self, val: int) -> None:
        self.vol_lbl.setText(f"{val}%")
        backend.set_volume(val)

    def _on_call(self, num: str) -> None:
        ok, msg = backend.place_call(num)
        self.dial_banner.show_msg(msg, ok=ok)

    def _on_answer(self) -> None:
        ok, msg = backend.answer_call()
        self.dial_banner.show_msg(msg, ok=ok)

    def _on_hangup(self) -> None:
        self.dial_banner.show_msg("Hanging up...", ok=True)
        self._spawn(
            backend.hangup_call,
            lambda r: self.dial_banner.show_msg(r[1], ok=r[0]),
        )

    def _show_link(self, mode: str) -> None:
        for m, b in self._link_btns:
            if b.property("active") != (m == mode):
                b.setProperty("active", m == mode)
                b.style().unpolish(b)
                b.style().polish(b)

    def _set_link(self, mode: str) -> None:
        if self._link_busy:
            return
        self._link_busy = True
        fn, text = {
            "bluetooth": (backend.use_bluetooth, "Switching to Bluetooth..."),
            "wifi": (backend.wifi_enable, "Connecting over Wi-Fi. If the phone asks, tick Always allow and tap Allow..."),
            "hotspot": (backend.hotspot_enable, "Turning on the phone's hotspot. This can take 30 seconds..."),
        }[mode]
        for _m, b in self._link_btns:
            b.setEnabled(False)

        def _done(res):
            self._link_busy = False
            for _m, b in self._link_btns:
                b.setEnabled(True)
            for ban in (self.home_banner, self.dev_banner):
                ban.show_msg(res[1], ok=res[0])
            self._show_link(backend.link_mode())

        for ban in (self.home_banner, self.dev_banner):
            ban.show_msg(text, ok=True)
        self._spawn(fn, _done)

    def _dial_from_item(self, item: QListWidgetItem | None) -> None:
        if not item:
            return
        num = str(item.data(Qt.ItemDataRole.UserRole) or "")
        if num:
            self.dial_input.setText(num)
            self.switch_tab("dialer")

    def _call_from_contact_item(self, item: QListWidgetItem | None) -> None:
        self._dial_from_item(item)

    def _reconnect_audio(self) -> None:
        if not self._phone:
            return
        self.dev_banner.show_msg("Reconnecting A2DP audio profile...", ok=True)
        self._spawn(
            backend.reconnect_audio_profile,
            lambda r: self.dev_banner.show_msg(r[1], ok=r[0]),
            self._phone.path,
        )

    def _toggle_disconnect(self) -> None:
        if not self._phone:
            return
        self.dev_banner.show_msg("Disconnecting phone...", ok=True)
        self._spawn(
            backend.device_connect,
            lambda r: self.dev_banner.show_msg(r[1], ok=r[0]),
            self._phone.path,
            False,
        )

    def _launch_scrcpy(self) -> None:
        self._spawn(backend.launch_scrcpy, lambda r: [b.show_msg(r[1], ok=r[0]) for b in (self.home_banner, self.dev_banner)])

    def _save_adb_pref(self, _state: int) -> None:
        cfg = backend.load_config()
        cfg["allow_adb_calls"] = self.adb_chk.isChecked()
        backend.save_config(cfg)
        self._refresh_state()

    def _save_notif_pref(self, _state: int) -> None:
        cfg = backend.load_config()
        cfg["mirror_notifications"] = self.notif_chk.isChecked()
        backend.save_config(cfg)

    def _toggle_keepalive(self, on: bool) -> None:
        def _done(res):
            ok, msg = res
            if ok:
                cfg = backend.load_config()
                cfg["keepalive"] = on
                backend.save_config(cfg)
            else:
                self.keep_chk.setChecked(not on)
            self.dev_banner.show_msg(("Keep-alive is on." if on else "Keep-alive is off.") if ok else msg, ok=ok)

        self._spawn(backend.keepalive, _done, "start" if on else "stop")

    # ---------------- Notifications Page ----------------

    def _build_alerts_page(self) -> None:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(12)
        t = QLabel("Notifications")
        t.setObjectName("sectionTitle")
        lay.addWidget(t)
        self.alerts_empty = QLabel("Nothing new on your phone.")
        self.alerts_empty.setObjectName("muted")
        lay.addWidget(self.alerts_empty)
        self.alerts_list = QListWidget()
        self.alerts_list.setMinimumHeight(120)
        self.alerts_list.setMinimumWidth(60)
        self.alerts_list.setWordWrap(True)
        self.alerts_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        lay.addWidget(self.alerts_list, stretch=1)
        self._add_page(page)

    def _poll_files(self) -> None:
        """Pick up what the background watcher has synced."""
        for path, reload in (
            (notifications.STORE, self._render_alerts),
            (backend.MESSAGES_FILE, self._reload_messages),
        ):
            try:
                m = path.stat().st_mtime_ns
            except OSError:
                m = 0
            if self._mtimes.get(path) != m:
                self._mtimes[path] = m
                reload()

    def _reload_messages(self) -> None:
        self._messages = backend.load_cached_messages()
        self._render_messages()
        self._render_home_peeks()

    def _render_alerts(self) -> None:
        items = notifications.load()
        self.alerts_list.clear()
        for n in items:
            when = dt.datetime.fromtimestamp(n.when / 1000).strftime("%H:%M") if n.when else ""
            head = "  ·  ".join(x for x in (n.app, n.title, when) if x)
            self.alerts_list.addItem(QListWidgetItem(f"{head}\n{n.text[:240]}".rstrip()))
        self.alerts_empty.setVisible(not items)
        self._render_home_peeks()

    # ---------------- Single-Instance IPC ----------------

    def _start_ipc_server(self) -> None:
        try:
            if os.path.exists(backend.SOCK_PATH):
                os.unlink(backend.SOCK_PATH)
        except OSError:
            pass

        def _serve():
            srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                srv.bind(backend.SOCK_PATH)
                srv.listen(4)
                while True:
                    conn, _ = srv.accept()
                    try:
                        data = conn.recv(256).decode("utf-8", "ignore").strip()
                        if data:
                            self.ipc_command.emit(data)
                    finally:
                        conn.close()
            except OSError:
                pass

        t = threading.Thread(target=_serve, daemon=True)
        t.start()

    def _handle_ipc(self, cmd: str) -> None:
        if cmd.startswith("tab:"):
            tab = cmd.split(":", 1)[1].strip()
            self.switch_tab(tab)
            self.show()
            self.raise_()
            self.activateWindow()
        elif cmd == "quit":
            self.close()

    def closeEvent(self, event) -> None:
        try:
            if os.path.exists(backend.SOCK_PATH):
                os.unlink(backend.SOCK_PATH)
        except OSError:
            pass
        super().closeEvent(event)


class QuickPopupWindow(QWidget):
    """Minimal, airy Phone Dock quick-dock popup anchored beneath the polybar."""

    def __init__(self) -> None:
        super().__init__()
        self.palette = get_palette()
        self.setWindowFlags(
            Qt.WindowType.Popup
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFixedWidth(280)

        shell = QFrame(self)
        shell.setObjectName("popupShell")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(shell)

        lay = QVBoxLayout(shell)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(12)

        phone = backend.active_phone()

        # Minimal header: phone name + battery pill
        hdr = QHBoxLayout()
        name_lbl = QLabel(f"󰄜  {phone.name}" if phone else "󰂲  No phone")
        name_lbl.setObjectName("strong")
        hdr.addWidget(name_lbl, stretch=1)
        if phone and phone.battery is not None:
            batt = QLabel(f"󰁹 {phone.battery}%")
            batt.setObjectName("pill")
            hdr.addWidget(batt)
        lay.addLayout(hdr)

        rows = QVBoxLayout()
        rows.setSpacing(0)
        for glyph, title, cb in (
            ("󰏲", "Phone", lambda: self._open("dialer")),
            ("󰍡", "Messages", lambda: self._open("messages")),
            ("󰂚", "Notifications", lambda: self._open("alerts")),
            ("󰋚", "Recents", lambda: self._open("recents")),
            ("󰍹", "Mirror screen", self._mirror),
        ):
            b = QPushButton(f"{glyph}  {title}")
            b.setObjectName("menuRow")
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _c=False, f=cb: f())
            rows.addWidget(b)
        lay.addLayout(rows)

        # Slim 1-line media strip
        media_row = QFrame()
        media_row.setObjectName("cardSubtle")
        ml = QHBoxLayout(media_row)
        ml.setContentsMargins(10, 7, 8, 7)
        ml.setSpacing(6)

        self.media_lbl = QLabel("Nothing playing")
        ml.addWidget(self.media_lbl, stretch=1)

        prev_btn = QPushButton("󰒮")
        prev_btn.setObjectName("mediaBtn")
        prev_btn.setFixedSize(28, 28)
        prev_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        prev_btn.clicked.connect(lambda: self._media_action("previous"))

        self.play_btn = QPushButton("󰐊")
        self.play_btn.setObjectName("mediaPlayBtn")
        self.play_btn.setFixedSize(30, 30)
        self.play_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.play_btn.clicked.connect(lambda: self._media_action("playpause"))

        next_btn = QPushButton("󰒭")
        next_btn.setObjectName("mediaBtn")
        next_btn.setFixedSize(28, 28)
        next_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        next_btn.clicked.connect(lambda: self._media_action("next"))

        ml.addWidget(prev_btn)
        ml.addWidget(self.play_btn)
        ml.addWidget(next_btn)
        lay.addWidget(media_row)
        self._update_media_strip(phone)

        # Single clean footer action row
        foot = QHBoxLayout()
        foot.setSpacing(8)
        dash_btn = QPushButton("Open dashboard")
        dash_btn.setObjectName("primaryBtn")
        dash_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        dash_btn.clicked.connect(lambda: self._open("home"))
        foot.addWidget(dash_btn, stretch=1)

        dev_btn = QPushButton("󰒓")
        dev_btn.setObjectName("actionBtn")
        dev_btn.setFixedSize(38, 36)
        dev_btn.setToolTip("Device & Bluetooth Settings")
        dev_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        dev_btn.clicked.connect(lambda: self._open("device"))
        foot.addWidget(dev_btn)
        lay.addLayout(foot)

        self.adjustSize()
        self._position_near_cursor()

    def _update_media_strip(self, phone: backend.PhoneDevice | None) -> None:
        if not phone:
            self.media_lbl.setText("No phone")
            self.play_btn.setText("󰐊")
            return
        title = phone.track_title or ("Playing" if phone.media_status == "playing" else "No media")
        if len(title) > 18:
            title = title[:17] + "…"
        self.media_lbl.setText(f"󰎈  {title}")
        self.play_btn.setText("󰏤" if phone.media_status == "playing" else "󰐊")

    def _position_near_cursor(self) -> None:
        pos = QCursor.pos()
        screen = QGuiApplication.screenAt(pos) or QGuiApplication.primaryScreen()
        geo = screen.availableGeometry()
        x = pos.x() - self.width() // 2
        x = max(geo.left() + 8, min(x, geo.right() - self.width() - 8))
        y = max(geo.top() + 34, min(pos.y() + 14, geo.bottom() - self.height() - 8))
        self.move(x, y)

    def _open(self, tab: str) -> None:
        self.close()
        import subprocess

        subprocess.Popen(
            [str(Path.home() / ".local" / "bin" / "phone-car"), "open", tab],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )

    def _mirror(self) -> None:
        self.close()
        backend.launch_scrcpy()

    def _media_action(self, act: str) -> None:
        backend.media_action(act)
        self._update_media_strip(backend.active_phone())

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.close()
        super().keyPressEvent(event)


class IncomingCallWindow(QWidget):
    """Phone Dock-style floating incoming/active call banner at top-center of screen."""

    call_ipc = pyqtSignal(str)
    audio_ready = pyqtSignal(object)

    def __init__(self, state: str = "ringing", number: str = "", name: str = "", demo: bool = False) -> None:
        super().__init__()
        self.palette = get_palette()
        self._state = state
        self._number = number
        self._name = name
        self._demo = demo
        self._pulse = False
        self._seconds = 0

        self.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.X11BypassWindowManagerHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setFixedWidth(min(440, QGuiApplication.primaryScreen().availableGeometry().width() - 16))

        self.shell = QFrame(self)
        self.shell.setObjectName("callShell")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self.shell)

        col = QVBoxLayout(self.shell)
        col.setContentsMargins(16, 14, 14, 14)
        col.setSpacing(12)
        row = QHBoxLayout()
        row.setSpacing(14)
        col.addLayout(row)

        self.avatar = QLabel("󰏲")
        self.avatar.setObjectName("art")
        self.avatar.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.avatar.setFixedSize(54, 54)
        row.addWidget(self.avatar)

        meta = QVBoxLayout()
        meta.setSpacing(2)
        self.eyebrow = QLabel("")
        self.eyebrow.setObjectName("callState")
        self.name_lbl = QLabel("")
        self.name_lbl.setObjectName("callName")
        self.num_lbl = QLabel("")
        self.num_lbl.setObjectName("muted")
        meta.addWidget(self.eyebrow)
        for lbl in (self.name_lbl, self.num_lbl):
            lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            meta.addWidget(lbl)
        row.addLayout(meta, stretch=1)

        btns = QHBoxLayout()
        btns.setSpacing(8)
        self.decline_btn = QPushButton("󰏵")
        self.decline_btn.setFixedSize(46, 46)
        self.decline_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.decline_btn.setObjectName("hangupBtn")
        self.decline_btn.setToolTip("Decline / Hang Up")
        self.decline_btn.clicked.connect(self._on_decline)
        btns.addWidget(self.decline_btn)

        self.answer_btn = QPushButton("󰏲")
        self.answer_btn.setFixedSize(46, 46)
        self.answer_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.answer_btn.setObjectName("callBtn")
        self.answer_btn.setToolTip("Answer")
        self.answer_btn.clicked.connect(self._on_answer)
        btns.addWidget(self.answer_btn)

        dismiss = QPushButton("×")
        dismiss.setFixedSize(26, 26)
        dismiss.setCursor(Qt.CursorShape.PointingHandCursor)
        dismiss.setToolTip("Hide banner")
        dismiss.clicked.connect(self.close)
        btns.addWidget(dismiss, alignment=Qt.AlignmentFlag.AlignTop)

        row.addLayout(btns)

        self._audio_rows: dict[str, QVBoxLayout] = {}
        self._audio_shown: dict[str, tuple] = {}
        self._audio_busy = False
        for key, text in (("output", "Hear on"), ("input", "Speak into")):
            box = QVBoxLayout()
            box.setSpacing(4)
            lbl = QLabel(text)
            lbl.setObjectName("muted")
            box.addWidget(lbl)
            col.addLayout(box)
            self._audio_rows[key] = box
        self.audio_ready.connect(self._show_audio)
        self._show_audio(backend.call_audio())

        self._pulse = False
        self._pulse_timer = QTimer(self)
        self._pulse_timer.timeout.connect(self._tick)
        self._pulse_timer.start(1000)

        self.apply_state(state, number, name)
        self.adjustSize()
        self._position_top_center()

        self.call_ipc.connect(self._handle_ipc)
        self._start_ipc_server()

    def _show_audio(self, res: dict) -> None:
        self._audio_busy = False
        for key, box in self._audio_rows.items():
            choices, chosen = res[key]["choices"], res[key]["chosen"]
            state = (chosen, tuple(c["id"] for c in choices))
            if self._audio_shown.get(key) == state:
                continue
            self._audio_shown[key] = state
            while box.count() > 1:
                box.takeAt(1).widget().deleteLater()
            for c in choices:
                b = QPushButton(("󰄬  " if c["id"] == chosen else "   ") + c["label"])
                b.setObjectName("linkBtn")
                b.setProperty("active", c["id"] == chosen)
                b.setCursor(Qt.CursorShape.PointingHandCursor)
                b.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
                b.setStyleSheet("text-align: left;")
                b.setToolTip(c["label"])
                b.clicked.connect(lambda _c=False, k=key, i=c["id"]: self._choose_audio(k, i))
                box.addWidget(b)
            if not choices:
                none = QLabel("No device found")
                none.setObjectName("muted")
                box.addWidget(none)
            QTimer.singleShot(0, self._fit)

    def _fit(self) -> None:
        self.adjustSize()
        self._position_top_center()

    def _choose_audio(self, key: str, choice: str) -> None:
        backend.set_call_device(key, choice)
        self._audio_busy = False
        self._sync_audio()

    def _sync_audio(self) -> None:
        """Follow plugged-in devices and keep the call on the chosen ones."""
        if self._audio_busy:
            return
        self._audio_busy = True
        apply = not self._demo and self._state == "active"

        def _work():
            try:
                self.audio_ready.emit(backend.call_audio(apply))
            except RuntimeError:  # window already closed
                pass

        threading.Thread(target=_work, daemon=True).start()

    def _position_top_center(self) -> None:
        screen = QGuiApplication.primaryScreen()
        geo = screen.availableGeometry()
        x = geo.left() + (geo.width() - self.width()) // 2
        y = max(geo.top() + 12, 42)
        self.move(x, y)

    def apply_state(self, state: str, number: str, name: str) -> None:
        if state != self._state and state == "active":
            self._seconds = 0
        self._state = state
        self._number = number
        self._name = name

        display_name = name or number or "Unknown caller"
        sub = number if name and number else ("Unknown number (not in contacts)" if not name and number else "Caller ID hidden")
        if self._demo:
            sub = "Preview only"
        self.name_lbl.setText(display_name)
        self.num_lbl.setText(sub)

        if state == "ringing":
            self.eyebrow.setText("Incoming call")
            self._mark()
            self.answer_btn.show()
            self.decline_btn.setToolTip("Decline")
        else:
            mins, secs = divmod(self._seconds, 60)
            self.eyebrow.setText(f"In call  {mins:02d}:{secs:02d}")
            self._mark()
            self.answer_btn.hide()
            self.decline_btn.setToolTip("Hang Up")

    def _mark(self) -> None:
        self.shell.setProperty("ringing", self._state == "ringing")
        self.shell.setProperty("pulse", self._state == "ringing" and self._pulse)
        self.shell.style().unpolish(self.shell)
        self.shell.style().polish(self.shell)

    def _tick(self) -> None:
        self._pulse = not self._pulse
        self._sync_audio()
        if self._state == "ringing":
            self._mark()
        else:
            self._seconds += 1
            mins, secs = divmod(self._seconds, 60)
            self.eyebrow.setText(f"In call  {mins:02d}:{secs:02d}")

    def _on_answer(self) -> None:
        if self._demo:
            self.apply_state("active", self._number, self._name)
            return
        ok, msg = backend.answer_call()
        if ok:
            self.apply_state("active", self._number, self._name)
        else:
            self.num_lbl.setText(msg)

    def _on_decline(self) -> None:
        if self._demo:
            self.close()
            return
        backend.hangup_call()
        self.close()

    def _start_ipc_server(self) -> None:
        try:
            if os.path.exists(backend.CALL_SOCK_PATH):
                os.unlink(backend.CALL_SOCK_PATH)
        except OSError:
            pass

        def _serve():
            srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                srv.bind(backend.CALL_SOCK_PATH)
                srv.listen(4)
                while True:
                    conn, _ = srv.accept()
                    try:
                        data = conn.recv(512).decode("utf-8", "ignore").strip()
                        if data:
                            self.call_ipc.emit(data)
                    finally:
                        conn.close()
            except OSError:
                pass

        threading.Thread(target=_serve, daemon=True).start()

    def _handle_ipc(self, cmd: str) -> None:
        if cmd == "close":
            self.close()
        elif cmd.startswith("update|"):
            parts = cmd.split("|", 3)
            if len(parts) == 4:
                self.apply_state(parts[1], parts[2], parts[3])

    def closeEvent(self, event) -> None:
        self._pulse_timer.stop()
        try:
            if os.path.exists(backend.CALL_SOCK_PATH):
                os.unlink(backend.CALL_SOCK_PATH)
        except OSError:
            pass
        if not self._demo:
            backend.end_call_audio()
        super().closeEvent(event)


def send_ipc(cmd: str) -> bool:
    if not os.path.exists(backend.SOCK_PATH):
        return False
    try:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(0.8)
        s.connect(backend.SOCK_PATH)
        s.sendall(cmd.encode("utf-8"))
        s.close()
        return True
    except OSError:
        return False


def main() -> int:
    mode = sys.argv[1] if len(sys.argv) > 1 else "dashboard"
    arg = sys.argv[2] if len(sys.argv) > 2 else "home"

    if mode == "dashboard":
        if send_ipc(f"tab:{arg}"):
            return 0

    app = QApplication(sys.argv)
    app.setStyleSheet(build_stylesheet(get_palette()))
    app.setApplicationName("phone-car")

    if mode == "popup":
        win = QuickPopupWindow()
        win.show()
        win.activateWindow()
    elif mode == "incoming":
        st = sys.argv[2] if len(sys.argv) > 2 else "ringing"
        num = sys.argv[3] if len(sys.argv) > 3 else ""
        name = sys.argv[4] if len(sys.argv) > 4 else ""
        demo = len(sys.argv) > 5 and sys.argv[5] == "--demo"
        win = IncomingCallWindow(state=st, number=num, name=name, demo=demo)
        win.show()
    else:
        win = DashboardWindow(initial_tab=arg)
        win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
