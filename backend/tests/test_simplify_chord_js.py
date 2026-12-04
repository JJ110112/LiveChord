"""frontend/js/utils.js simplifyChord — the player's 簡化 (simple chords) mode.

Beginners practise a song with plain triads first (like a chord site's
"Simplified" view): a 7th, 9th, 6th or slash bass is extra notes they are not
ready for, but the chord's colour (major / minor / diminished) must survive —
turning Dbm7 into Db would teach a wrong chord, not an easier one.

Runs the function under Node; skipped where Node is not installed.
"""

import json
import shutil
import subprocess
import unittest
from pathlib import Path

JS = Path(__file__).resolve().parents[2] / "frontend" / "js" / "utils.js"
NODE = shutil.which("node")


def simplify(names):
    src = JS.read_text(encoding="utf-8")
    start = src.index("function simplifyChord")
    body = src[start:src.index("// ---- 簡譜", start)]
    script = body + f"process.stdout.write(JSON.stringify({json.dumps(names)}.map(simplifyChord)));"
    out = subprocess.run([NODE, "-e", script], capture_output=True, text=True,
                         encoding="utf-8", errors="replace", timeout=30)
    if out.returncode:
        raise AssertionError(out.stderr)
    return dict(zip(names, json.loads(out.stdout)))


@unittest.skipUnless(NODE, "node not installed")
class SimplifyChordTest(unittest.TestCase):
    def test_extensions_and_slash_bass_drop_but_quality_stays(self):
        got = simplify(["Dbm7", "Bmaj7", "Eb7/G", "Fm6", "G9", "Cadd9", "F#m7", "CmMaj7", "BbM7"])
        self.assertEqual(got, {"Dbm7": "Dbm", "Bmaj7": "B", "Eb7/G": "Eb", "Fm6": "Fm",
                               "G9": "G", "Cadd9": "C", "F#m7": "F#m", "CmMaj7": "Cm", "BbM7": "Bb"})

    def test_diminished_augmented_and_sus_keep_their_sound(self):
        # m7b5 / dim7 still sound diminished; maj7 must not be read as minor.
        got = simplify(["Dm7b5", "Cdim7", "Co7", "Caug", "Ebsus4", "Csus2"])
        self.assertEqual(got, {"Dm7b5": "Ddim", "Cdim7": "Cdim", "Co7": "Cdim", "Caug": "Caug",
                               "Ebsus4": "Ebsus4", "Csus2": "Csus2"})

    def test_plain_triads_and_no_chord_are_untouched(self):
        self.assertEqual(simplify(["C", "Abm", "N"]), {"C": "C", "Abm": "Abm", "N": "N"})


    def test_backend_twin_agrees_with_the_player(self):
        # /api/ai/accompaniment?simplify=1 simplifies server-side; if the two
        # drifted, the accompaniment would play a different chord than the card.
        import sys
        sys.path.insert(0, str(JS.parents[2] / "backend"))
        from ai.chord_simplify import simplify_chord
        names = ["Dbm7", "Bmaj7", "Eb7/G", "Fm6", "G9", "Cadd9", "F#m7", "CmMaj7", "BbM7",
                 "Dm7b5", "Cdim7", "Co7", "Caug", "Ebsus4", "Csus2", "Gb7sus4", "C", "Abm",
                 "N", "C/E", "Am/G", "E+", "Bø7", "C-7"]
        js = simplify(names)
        self.assertEqual({n: simplify_chord(n) for n in names}, js)


if __name__ == "__main__":
    unittest.main()
