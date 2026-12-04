"""Lead-sheet import gives sections real start times: the sheet knows which
chords form the verse / chorus, the player's chord timeline knows when they
sound. These pin that lyrics are never read as chords, that headers map to
section types, and that sections land where their chords start."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from lead_sheet_import import align_sections, lines_from_boxes, parse_sheet  # noqa: E402

SHEET = """[Intro]
B E/B B E/B

[Verse 1]
     C#m9    F#13      BM7
Sarang da biseuthae geurae da biseuthae
A#m7b5 D#7  G#M7
Neoneun dareugil baranneunde

[Chorus]
C#/D#        G#M7  C7 Fm7
Ijen baekpalshipdo dallajin neoye pyojeong

[Intro]
C7 Fm7 D#m7 G#9

[Outro]
A#m7  C#/D#  G#M7
"""


def test_parse_sections_types_and_chords_only():
    secs = parse_sheet(SHEET)
    assert [s["type"] for s in secs] == ["intro", "verse", "chorus", "instrumental", "outro"]
    # lyric words ("da", "biseuthae", "Neoneun") must never become chords
    assert secs[1]["chords"] == ["C#m9", "F#13", "Bmaj7", "A#m7b5", "D#7", "G#maj7"]


def test_ocr_boxes_regroup_into_lines():
    boxes = [{"text": "E/B", "x0": 45, "y0": 28, "x1": 70, "y1": 44},
             {"text": "B", "x0": 15, "y0": 30, "x1": 25, "y1": 46},   # same line, 2 px lower
             {"text": "[Verse 1]", "x0": 18, "y0": 79, "x1": 90, "y1": 95}]
    assert lines_from_boxes(boxes).splitlines() == ["B E/B", "[Verse 1]"]


def _timeline(names, beat=2.0):
    return [{"chord": n, "time": i * beat, "end": (i + 1) * beat} for i, n in enumerate(names)]


def test_sections_start_where_their_chords_start():
    # Song (flat spelling, intro repeated twice, which the sheet lists once):
    song = (["B", "E/B", "B", "E/B"] * 2
            + ["Dbm9", "Gb13", "Bmaj7", "Bbm7b5", "Eb7", "Abmaj7"]
            + ["Db/Eb", "Abmaj7", "C7", "Fm7"]
            + ["C7", "Fm7", "Ebm7", "Ab9"]
            + ["Bbm7", "Db/Eb", "Abmaj7"])
    res = align_sections(parse_sheet(SHEET), _timeline(song))
    starts = {s["label"] + str(i): s["start"] for i, s in enumerate(res["sections"])}
    assert starts["Intro0"] == 0.0
    assert starts["Verse 11"] == 16.0      # 8 intro chords × 2 s
    assert starts["Chorus2"] == 28.0
    assert res["summary"]["confidence"] == "high"
