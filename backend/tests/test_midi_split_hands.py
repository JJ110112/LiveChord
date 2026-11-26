"""split_hands must honour explicit hand track names.

Why: sheet music via OMR is written by score_parser.to_midi as "Right hand" /
"Left hand" tracks. A melody-only arrangement (bass staff all rests, e.g.
"Always remember us this way") has a near-empty LH track; the heuristic path
dropped it (< 4 notes) and median-split the melody, so 132 of 309 melody notes
showed up as left hand in the player.
"""

import sys
from pathlib import Path

import pretty_midi

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from midi_ingest import split_hands  # noqa: E402


def _track(name, pitches):
    inst = pretty_midi.Instrument(program=0, name=name)
    for i, p in enumerate(pitches):
        inst.notes.append(pretty_midi.Note(velocity=80, pitch=p, start=i * 0.5, end=i * 0.5 + 0.5))
    return inst


def test_melody_only_score_keeps_whole_melody_in_right_hand():
    melody = [67, 69, 71, 72, 74, 76, 77, 79] * 4      # all above middle C
    m = pretty_midi.PrettyMIDI()
    m.instruments += [_track("Right hand", melody), _track("Left hand", [60])]
    lh, rh = split_hands(m)
    assert len(rh) == len(melody)
    assert [n[2] for n in lh] == [60]


def test_named_hands_win_over_pitch_heuristic():
    # Hands cross: LH plays above RH for a passage. Names, not mean pitch, decide.
    m = pretty_midi.PrettyMIDI()
    m.instruments += [_track("Left hand", [72, 74, 76, 77]), _track("Right hand", [60, 62, 64, 65])]
    lh, rh = split_hands(m)
    assert [n[2] for n in lh] == [72, 74, 76, 77]
    assert [n[2] for n in rh] == [60, 62, 64, 65]


def test_unnamed_single_track_still_splits_at_middle_c():
    m = pretty_midi.PrettyMIDI()
    m.instruments.append(_track("Piano", [48, 52, 55, 72, 76, 79]))
    lh, rh = split_hands(m)
    assert [n[2] for n in lh] == [48, 52, 55]
    assert [n[2] for n in rh] == [72, 76, 79]
