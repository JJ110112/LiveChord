"""Printed chord symbols → timed chords.

Why: OMR reads no chord symbols, so a lead sheet's printed "Am F C G" was
replaced by chords guessed from the melody (Gsus2 where the sheet says F).
These tests pin what makes the printed symbols trustworthy: real symbols are
parsed and placed on the note printed under them, while lyrics that happen to
look like a chord ("A", "Am" under the notes) and titles / tempo marks are not.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sheet_chords import chord_timeline, parse_chord_token, place_chords, split_box  # noqa: E402
from midi_ingest import sheet_chord_timeline  # noqa: E402


def test_parses_lead_sheet_spellings():
    assert parse_chord_token("Am") == "Am"
    assert parse_chord_token("B♭") == "Bb"
    assert parse_chord_token("F#m7") == "F#m7"
    assert parse_chord_token("CM7") == "Cmaj7"
    assert parse_chord_token("G7sus4") == "G7sus4"
    assert parse_chord_token("C/E") == "C/E"
    assert parse_chord_token("Bdim") == "Bdim"


def test_rejects_text_that_is_not_a_chord():
    for t in ["Always", "Lady", "√=69", "5", "I", "A-ri-zo-na", "Gaga/arr.", "page"]:
        assert parse_chord_token(t) is None, t


def test_merged_box_is_split_with_positions():
    words = split_box("F   G   Am", 100, 200)
    assert [w for w, _ in words] == ["F", "G", "Am"]
    assert words[0][1] == 100 and words[1][1] < words[2][1]


def _box(text, x, y):
    return {"text": text, "x0": x, "y0": y - 8, "x1": x + 12 * len(text), "y1": y + 8}


# One system: treble notes around y=300 at x 440 (t=1.0) and 620 (t=3.0),
# bass notes at y=400. A chord row at y=230, a lyric line at y=345.
ANCHORS = [
    {"page": 0, "time": 1.0, "x": 440, "y": 305, "staff": 1},
    {"page": 0, "time": 2.0, "x": 530, "y": 295, "staff": 1},
    {"page": 0, "time": 3.0, "x": 620, "y": 310, "staff": 1},
    {"page": 0, "time": 1.0, "x": 440, "y": 400, "staff": 2},
    {"page": 0, "time": 3.0, "x": 620, "y": 400, "staff": 2},
]


def test_symbol_takes_the_time_of_the_note_printed_under_it():
    pages = [[_box("Am", 428, 230), _box("F", 606, 230)]]
    got = place_chords(pages, ANCHORS, page_heights=[1900])
    assert got == [{"time": 1.0, "chord": "Am"}, {"time": 3.0, "chord": "F"}]


def test_lyric_between_the_staves_is_not_a_chord():
    # "A" and "Am" sung under the treble notes, above the bass staff.
    pages = [[_box("A", 430, 345), _box("Am", 610, 345)]]
    assert place_chords(pages, ANCHORS, page_heights=[1900]) == []


def test_text_far_above_the_staff_is_not_a_chord():
    pages = [[_box("C", 440, 40)]]          # e.g. a header letter
    assert place_chords(pages, ANCHORS, page_heights=[1900]) == []


def test_timeline_lasts_to_next_symbol_and_keeps_pickup_detection():
    timeline = chord_timeline([{"time": 1.0, "chord": "Am"}, {"time": 3.0, "chord": "F"}], 5.0)
    assert timeline == [{"time": 1.0, "end": 3.0, "chord": "Am"},
                        {"time": 3.0, "end": 5.0, "chord": "F"}]
    warnings = []
    detected = [{"time": 0.0, "end": 2.0, "chord": "Gsus4"}, {"time": 2.0, "end": 5.0, "chord": "Csus2"}]
    out = sheet_chord_timeline([{"time": 1.0, "chord": "Am"}, {"time": 3.0, "chord": "Xq"}],
                               detected, 5.0, warnings)
    assert [(c["time"], c["end"], c["chord"]) for c in out] == [(0.0, 1.0, "Gsus4"), (1.0, 5.0, "Am")]
    assert warnings and "Xq" in warnings[0]   # an unreadable symbol is reported, not silently used
