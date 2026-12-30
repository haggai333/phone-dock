import sys, unittest
from unittest import mock
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import backend as B
import notifications as N
import watcher as W
from vcards import build_bmessage, parse_bmessage_body

BLOCK = """
  flags=0x10
    when=1798646790441
        android.title=String (Abebe (work))
        android.text=SpannableString (line one
line two (ok))
        android.showWhen=Boolean (true)
"""
class T(unittest.TestCase):
    def test_parse_multiline(self):
        n = N.parse("0|com.whatsapp|1|a|10", BLOCK)
        self.assertEqual((n.app, n.title, n.text, n.flags), ("WhatsApp", "Abebe (work)", "line one\nline two (ok)", 0x10))
        self.assertTrue(n.wanted)
    def test_ongoing_and_summary_hidden(self):
        for f in ("0x2", "0x40", "0x200"):
            self.assertFalse(N.parse("0|com.x.y|1|a|1", BLOCK.replace("0x10", f)).wanted)
    def test_null_text(self):
        self.assertFalse(N.parse("0|com.x.y|1|a|1", " flags=0x0\n android.title=null\n android.text=null\n").wanted)
    def test_tracker(self):
        t = N.Tracker(); a = N.parse("0|com.x.y|1|a|1", BLOCK)
        self.assertEqual(t.update([a]), [])
        self.assertEqual(t.update([a]), [])
        b = N.parse("0|com.x.y|1|a|1", BLOCK.replace("line one", "new"))
        self.assertEqual(t.update([b]), [b])
        t.update([]); self.assertEqual(t.update([b]), [b])
    def test_audio_stream_detection(self):
        self.assertTrue(B._is_audio_stream(["/opt/scrcpy", "-s", "x", "--no-video", ""]))
        self.assertFalse(B._is_audio_stream(["/opt/scrcpy", "-s", "x", ""]))  # a normal mirror
        self.assertFalse(B._is_audio_stream(["python3", "--no-video"]))
        self.assertFalse(B._is_audio_stream([]))
    def _run_watcher(self, states, mode="wifi", up=True):
        class Stop(Exception): pass
        with mock.patch.multiple(B, active_phone=lambda: None, list_phones=lambda connected_only=False: [], link_mode=lambda: mode,
                link_serial=lambda: "x", adb_available=lambda s="": up, write_call_state_file=lambda i: None,
                get_call_state=mock.Mock(side_effect=states + [Stop])), \
             mock.patch.object(W, "_spawn_banner") as banner, mock.patch.object(W, "_desktop_notify"), mock.patch.object(W, "_write_bar_label"), \
             mock.patch.object(W, "_send_call_ipc", return_value=False) as ipc, mock.patch.object(W.threading, "Thread"), \
             mock.patch.object(W.time, "sleep", side_effect=None if up and mode == "wifi" else Stop):
            try: W.main()
            except Stop: pass
        return banner, ipc
    RING = {"state": "ringing", "number": "1", "name": "A", "source": "adb"}
    IDLE = {"state": "idle", "number": "", "name": "", "source": "adb"}
    LOST = {"state": "idle", "number": "", "name": "", "source": "none"}
    def test_call_popup_without_bluetooth(self):
        banner, _ = self._run_watcher([self.IDLE, self.RING])
        banner.assert_called_once_with("ringing", "1", "A")
    def test_missed_answer_keeps_popup(self):
        banner, ipc = self._run_watcher([self.RING, self.LOST, self.RING])
        self.assertEqual(banner.call_count, 1); self.assertNotIn(mock.call("close"), ipc.call_args_list)
    def test_popup_closes_when_call_ends(self):
        self.assertIn(mock.call("close"), self._run_watcher([self.RING, self.IDLE])[1].call_args_list)
    def test_no_popup_when_unreachable(self):
        self._run_watcher([self.RING], mode="bluetooth")[0].assert_not_called()
    def test_call_devices(self):
        card = {"name": "alsa_output.pci-0.stereo", "description": "Built-in", "index": 1, "active_port": "spk", "ports": [
            {"name": "spk", "description": "Speakers", "availability": "availability unknown"},
            {"name": "hp", "description": "Headphones", "availability": "not available"}]}
        usb = {"name": "alsa_output.usb-x", "description": "USB Headset", "index": 2, "ports": []}
        mon = {"name": "alsa_output.pci-0.stereo.monitor", "description": "Monitor", "ports": []}
        ch = B._device_choices([card, usb, mon])
        self.assertEqual([c["label"] for c in ch], ["Speakers", "USB Headset"])
        card["ports"][1]["availability"] = "available"
        ch = B._device_choices([card, usb])
        self.assertEqual([c["label"] for c in ch], ["Speakers", "Headphones", "USB Headset"])
        self.assertEqual(B._pick(ch, "alsa_output.usb-x|", "")["label"], "USB Headset")
        self.assertEqual(B._pick(ch, "unplugged|", card["name"])["label"], "Speakers")
    def test_earbuds_listed_in_music_mode(self):
        cards = {"AA_BB_CC_DD_EE_FF": {"label": "AirPods"}}
        self.assertEqual([c["label"] for c in B._with_sleeping_earbuds([], cards)], ["AirPods"])
        live = B._device_choices([{"name": "bluez_input.AA_BB_CC_DD_EE_FF.0", "description": "AirPods", "index": 5, "ports": []}])
        self.assertEqual(len(B._with_sleeping_earbuds(live, cards)), 1)
        self.assertEqual(live[0]["id"], "bluez:AA_BB_CC_DD_EE_FF")
    def test_exact_battery(self):
        import json, tempfile, time
        from pathlib import Path
        self.assertEqual(B.parse_battery("  Charge counter: 5\n  level: 13\n  scale: 100\n"), 13)
        self.assertIsNone(B.parse_battery("error: closed"))
        old = B.BATTERY_FILE
        with tempfile.TemporaryDirectory() as d:
            B.BATTERY_FILE = Path(d) / "b.json"
            try:
                self.assertIsNone(B.exact_battery("A"))
                B.BATTERY_FILE.write_text(json.dumps({"address": "A", "level": 13, "time": time.time()}))
                self.assertEqual((B.exact_battery("A"), B.exact_battery("B")), (13, None))
                B.BATTERY_FILE.write_text(json.dumps({"address": "A", "level": 13, "time": time.time() - 600}))
                self.assertIsNone(B.exact_battery("A"))
            finally:
                B.BATTERY_FILE = old
    def test_only_encrypted_ports_accepted(self):
        import socket, threading
        def fake(reply):
            srv = socket.create_server(("127.0.0.1", 0))
            def run():
                c, _ = srv.accept(); c.recv(200); c.sendall(reply); c.close(); srv.close()
            threading.Thread(target=run, daemon=True).start()
            return srv.getsockname()[1]
        self.assertTrue(B.offers_encryption("127.0.0.1", fake(b"STLS" + bytes(20))))
        self.assertFalse(B.offers_encryption("127.0.0.1", fake(b"AUTH" + bytes(20))))
        self.assertFalse(B.offers_encryption("127.0.0.1", 1))
    def test_vault(self):
        import tempfile
        from pathlib import Path
        import vault
        old = vault._key
        try:
            with tempfile.TemporaryDirectory() as d:
                plain, enc = Path(d) / "m.json", Path(d) / "m.enc"
                vault._key = vault.Fernet.generate_key()
                plain.write_bytes(b"secret text")
                self.assertTrue(vault.absorb(plain, enc))
                self.assertFalse(plain.exists())
                self.assertNotIn(b"secret", enc.read_bytes())
                self.assertEqual(vault.load(enc), b"secret text")
                vault._key = vault.Fernet.generate_key()
                self.assertIsNone(vault.load(enc))
                plain.write_bytes(b"keep me")
                real, vault._cipher = vault._cipher, lambda: None
                try:
                    self.assertFalse(vault.absorb(plain, Path(d) / "x.enc"))
                    self.assertTrue(plain.exists())
                finally:
                    vault._cipher = real
        finally:
            vault._key = old
    def test_only_call_streams_move(self):
        self.assertTrue(B._is_call_stream({"properties": {"application.name": "PhoneDockCall"}}))
        self.assertTrue(B._is_call_stream({"properties": {"node.name": "bluez_input.B0_C2"}}))
        self.assertFalse(B._is_call_stream({"properties": {"application.name": "Firefox"}}))
    def test_bmessage_roundtrip(self):
        self.assertEqual(parse_bmessage_body(build_bmessage("+1", "héllo\nthere")), "héllo\nthere")
if __name__ == "__main__":
    unittest.main()
