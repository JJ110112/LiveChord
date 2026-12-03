"""Beat-4 snap: BTC often detects a change heard on the bar line almost a
beat early, on beat 4 of the previous bar (180 Degree Cm7: 36.94 s vs bar
line 37.72 s). The card then lights up early and the bar grid draws it in
the wrong bar. These tests pin when the change must move — and when a
beat-4 change is real music that must stay."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from beat4_anticipation_snap import maybe_snap_beat4_for_serve  # noqa: E402

BEAT = 1.0


def _song(changes_at_beats, n_bars=12, **extra):
    """4/4 grid, one beat per second; a chord starts at each listed beat."""
    beats = [i * BEAT for i in range(n_bars * 4 + 1)]
    downbeats = [b for i, b in enumerate(beats) if i % 4 == 0]
    starts = sorted(changes_at_beats)
    chords = []
    for k, s in enumerate(starts):
        end = starts[k + 1] if k + 1 < len(starts) else n_bars * 4
        chords.append({"chord": f"C{k}", "time": s * BEAT, "end": end * BEAT})
    return {"beats": beats, "downbeats": downbeats, "chords": chords, **extra}


# Bar-aligned song: changes on beats 1 / 3, plus one early change at 15.1
# (0.1 s after beat 4 of bar 4) that should be heard on the bar line 16.
_BAR_ALIGNED = [0, 4, 8, 10, 12, 15.1, 20, 24, 26, 28, 32, 36, 40]


def _times(data):
    return [c["time"] for c in data["chords"]]


def test_early_beat4_change_moves_to_bar_line_and_previous_chord_grows():
    data = maybe_snap_beat4_for_serve(_song(_BAR_ALIGNED))
    assert 16.0 in _times(data) and 15.1 not in _times(data)
    prev = next(c for c in data["chords"] if c["time"] == 12)
    assert prev["end"] == 16.0          # no gap left behind the moved chord
    assert data["beat4_snap_meta"]["moved"] == 1


def test_one_beat_push_into_next_chord_is_kept():
    # "Ab . Gm C7 |": C7 on beat 4 lasting one beat — moving it to the bar
    # line would erase it, so it stays.
    changes = [0, 4, 8, 10, 12, 14, 15, 16, 20, 24, 28, 32, 36, 40]
    data = maybe_snap_beat4_for_serve(_song(changes))
    assert 15 in _times(data)


def test_song_with_many_off_beat_changes_is_left_alone():
    # Changes mostly on beats 2 and 4: syncopation is the style, not error.
    changes = [0, 1, 3, 5, 7, 9, 11, 13, 15, 17, 19, 21, 23]
    data = maybe_snap_beat4_for_serve(_song(changes))
    assert _times(data) == changes
    assert data["beat4_snap_meta"]["reason"] == "changes-not-bar-aligned"


def test_song_with_many_beat4_pushes_is_left_alone():
    # Funk-style: beats 1/3 still dominant (≥60 %), but > 25 % of changes
    # anticipate the bar on beat 4 — that is the groove, so nothing moves.
    changes = [0, 4, 7.1, 10, 12, 15.1, 18, 20, 23.1, 26, 28, 31.1, 34, 36, 40]
    data = maybe_snap_beat4_for_serve(_song(changes))
    assert data["beat4_snap_meta"]["reason"] == "too-many-beat4-changes"
    assert 15.1 in _times(data)


def test_user_edited_boundary_is_never_moved():
    # Serving a user's version: 15.1 is the user's own edit (not an official
    # BTC time), so it must survive.
    official = [t for t in _BAR_ALIGNED if t != 15.1]
    data = maybe_snap_beat4_for_serve(_song(_BAR_ALIGNED), only_times=official)
    assert 15.1 in _times(data)


def test_compound_meter_is_skipped():
    data = maybe_snap_beat4_for_serve(_song(_BAR_ALIGNED, time_signature="6/8"))
    assert 15.1 in _times(data)
