"""Guitar / ukulele chord shapes must sound the chord they are named after.

The same shape is drawn on the player's chord cards and fretboard AND strummed
by the AI guitar accompaniment. The F-family barres were stored high-string
first (F = 1,1,2,3,3,1 sounds F Bb E Bb D F), so the diagram taught a wrong
grip and the accompaniment played Bb / D / E over an F chord.

Frets follow the player's reading (chord-render.js): baseFret > 1 with every
fret <= 5 means the frets are relative to baseFret.
"""
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import chord_diagrams as cd  # noqa: E402

NOTE = {"C": 0, "C#": 1, "Db": 1, "D": 2, "D#": 3, "Eb": 3, "E": 4, "F": 5, "F#": 6,
        "Gb": 6, "G": 7, "G#": 8, "Ab": 8, "A": 9, "A#": 10, "Bb": 10, "B": 11,
        "Cb": 11, "Fb": 4, "E#": 5, "B#": 0}
# Allowed tones per quality. dim allows the dim7 note: the usual ukulele dim
# grip is the four-note dim7 shape. Extended chords may add their 9th/11th/13th.
TONES = {"": [0, 4, 7], "m": [0, 3, 7], "7": [0, 4, 7, 10], "maj7": [0, 4, 7, 11],
         "m7": [0, 3, 7, 10], "dim": [0, 3, 6, 9], "dim7": [0, 3, 6, 9], "aug": [0, 4, 8],
         "sus2": [0, 2, 7], "sus4": [0, 5, 7], "6": [0, 4, 7, 9], "m6": [0, 3, 7, 9],
         "add9": [0, 2, 4, 7], "9": [0, 2, 4, 7, 10], "6/9": [0, 2, 4, 7, 9],
         "7sus4": [0, 5, 7, 10], "m7b5": [0, 3, 6, 10], "maj9": [0, 2, 4, 7, 11],
         "m9": [0, 2, 3, 7, 10]}
OPEN = {"guitar": [40, 45, 50, 55, 59, 64], "ukulele": [67, 60, 64, 69]}


def wrong_notes(name, shape, inst):
    m = re.match(r"^([A-G][b#]?)(.*)$", name)
    root, q = m.group(1), m.group(2)
    if q not in TONES:
        return None
    tones = {(NOTE[root] + i) % 12 for i in TONES[q]}
    frets = list(shape["strings"])
    base = shape.get("baseFret") or 1
    if base > 1 and max([f for f in frets if f > 0] or [0]) <= 5:
        frets = [f + base - 1 if f > 0 else f for f in frets]
    return [(OPEN[inst][s] + f) % 12 for s, f in enumerate(frets)
            if f >= 0 and (OPEN[inst][s] + f) % 12 not in tones]


class ChordShapeTest(unittest.TestCase):
    def test_every_chord_shape_plays_only_its_chord_tones(self):
        bad = {}
        for inst, db in (("guitar", cd.GUITAR_CHORDS), ("ukulele", cd.UKULELE_CHORDS)):
            for name, shape in db.items():
                w = wrong_notes(name, shape, inst)
                if w:
                    bad[f"{inst} {name}"] = (shape["strings"], w)
        self.assertEqual(bad, {})

    def test_every_voicing_alternative_plays_only_its_chord_tones(self):
        bad = {}
        for name, shapes in cd.GUITAR_VOICINGS.items():
            for v in shapes:
                w = wrong_notes(name, v, "guitar")
                if w:
                    bad[f"{name} {v['label']}"] = (v["strings"], w)
        self.assertEqual(bad, {})

    def test_f_barre_is_the_e_shape_low_string_first(self):
        self.assertEqual(cd.get_chord_diagram("F", "guitar")["strings"], [1, 3, 3, 2, 1, 1])


if __name__ == "__main__":
    unittest.main()
