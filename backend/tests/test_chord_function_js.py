"""frontend/js/chord-function.js — 和弦功能著色 on the player's chord cards.

The colours teach the player how a progression works: which chords are
home in the key, which ones pull towards another chord a fifth below
(五度圈 / secondary dominants) and which are borrowed or passing colour.
A wrong colour teaches the wrong harmony (a minor key's own V7 shown as
foreign, a borrowed ♭VII shown as a dominant), so these pin the musical
judgement, not the implementation.

Runs the module under Node; skipped where Node is not installed.
"""

import json
import shutil
import subprocess
import unittest
from pathlib import Path

JS = Path(__file__).resolve().parents[2] / "frontend" / "js" / "chord-function.js"
NODE = shutil.which("node")


def classify(chords, key="C", keys=None):
    cards = [{"chord": c} for c in chords]
    key_list = keys or [key] * len(chords)
    script = (
        f"const F = require({json.dumps(str(JS))});"
        f"const keys = {json.dumps(key_list)};"
        f"process.stdout.write(JSON.stringify(F.classify({json.dumps(cards)}, (i) => keys[i])));"
    )
    out = subprocess.run([NODE, "-e", script], capture_output=True, text=True,
                         encoding="utf-8", errors="replace", timeout=30)
    if out.returncode:
        raise AssertionError(out.stderr)
    return json.loads(out.stdout)


def cls(chords, **kw):
    return [r and r["cls"] for r in classify(chords, **kw)]


@unittest.skipUnless(NODE, "node not installed")
class TestDiatonicFunctions(unittest.TestCase):
    def test_major_key_functions(self):
        # I–vi–IV–V: tonic family, subdominant, dominant.
        self.assertEqual(cls(["C", "Am", "F", "G7", "C"]),
                         ["tonic", "tonic", "sub", "dom", "tonic"])
        self.assertEqual(classify(["G7"])[0]["roman"], "V7")
        self.assertEqual(classify(["Bdim"])[0]["roman"], "vii°")

    def test_minor_keys_own_dominant_is_not_foreign(self):
        # Harmonic-minor E7 in A minor is the key's dominant; flagging it as
        # a secondary dominant / borrowed chord would mis-teach every minor song.
        r = classify(["Am", "Dm", "E7", "Am"], key="Am")
        self.assertEqual([x["cls"] for x in r], ["tonic", "sub", "dom", "tonic"])
        self.assertEqual(r[0]["roman"], "i")
        self.assertEqual(r[2]["roman"], "V7")

    def test_slash_and_extensions_follow_the_root(self):
        self.assertEqual(cls(["C/E", "Fmaj7", "Dm7", "G7sus4"]),
                         ["tonic", "sub", "sub", "dom"])


@unittest.skipUnless(NODE, "node not installed")
class TestCircleOfFifths(unittest.TestCase):
    def test_secondary_dominant_names_its_target(self):
        r = classify(["C", "A7", "Dm", "G7", "C"])
        self.assertEqual(r[1]["cls"], "secdom")
        self.assertEqual(r[1]["roman"], "V7/ii")

    def test_chain_of_dominants(self):
        # E7 A7 D7 G7 C — each link falls a fifth onto the next.
        r = classify(["E7", "A7", "D7", "G7", "C"])
        self.assertEqual([x["cls"] for x in r], ["secdom", "secdom", "secdom", "dom", "tonic"])

    def test_held_chord_split_over_cards_still_resolves(self):
        # Auto-split cuts one bar of A7 into two cards; both are V/ii.
        self.assertEqual(cls(["A7", "A7", "Dm"]), ["secdom", "secdom", "sub"])
        # Same root re-voiced (B7 → B → Em in D major) is one dominant.
        self.assertEqual(cls(["B7", "B", "Em"], key="D"), ["secdom", "secdom", "sub"])

    def test_major_chord_that_does_not_resolve_is_not_secondary(self):
        # D major going to C is not a V/V (it never reaches G).
        self.assertEqual(cls(["C", "D", "C"])[1], "pass")

    def test_tritone_substitute(self):
        r = classify(["Dm7", "Db7", "C"])
        self.assertEqual(r[1]["cls"], "secdom")
        self.assertTrue(r[1]["roman"].startswith("subV"))


@unittest.skipUnless(NODE, "node not installed")
class TestBorrowedAndPassing(unittest.TestCase):
    def test_flat_seven_is_borrowed_not_dominant(self):
        r = classify(["C", "Bb", "F", "C"])
        self.assertEqual(r[1]["cls"], "pass")
        self.assertEqual(r[1]["kind"], "borrowed")
        self.assertEqual(r[1]["roman"], "♭VII")

    def test_minor_iv_in_major_is_borrowed(self):
        r = classify(["C", "F", "Fm", "C"])
        self.assertEqual((r[2]["cls"], r[2]["kind"], r[2]["roman"]), ("pass", "borrowed", "iv"))

    def test_chromatic_diminished_is_passing(self):
        r = classify(["C", "C#dim7", "Dm"])
        self.assertEqual((r[1]["cls"], r[1]["kind"]), ("pass", "passing"))

    def test_no_chord_is_left_uncoloured(self):
        self.assertEqual(cls(["N", "C"]), [None, "tonic"])


@unittest.skipUnless(NODE, "node not installed")
class TestModulation(unittest.TestCase):
    def test_colour_follows_the_key_at_each_card(self):
        # After a modulation to D, the D chord is home, not a foreign II.
        r = classify(["C", "G", "D", "A7", "D"], keys=["C", "C", "D", "D", "D"])
        self.assertEqual([x["cls"] for x in r], ["tonic", "dom", "tonic", "dom", "tonic"])


if __name__ == "__main__":
    unittest.main()
