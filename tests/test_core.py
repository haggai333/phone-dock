import sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import notifications as N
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
    def test_bmessage_roundtrip(self):
        self.assertEqual(parse_bmessage_body(build_bmessage("+1", "héllo\nthere")), "héllo\nthere")
if __name__ == "__main__":
    unittest.main()
