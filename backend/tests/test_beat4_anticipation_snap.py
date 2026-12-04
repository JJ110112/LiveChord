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
    assert 16.0 not in _times(data)     # stays on beat 4 (only tidied onto the beat)
    assert 15.0 in _times(data)


def test_user_edited_boundary_is_never_moved():
    # Serving a user's version: 15.1 is the user's own edit (not an official
    # BTC time), so it must survive.
    official = [t for t in _BAR_ALIGNED if t != 15.1]
    data = maybe_snap_beat4_for_serve(_song(_BAR_ALIGNED), only_times=official)
    assert 15.1 in _times(data)


def test_compound_meter_is_skipped():
    data = maybe_snap_beat4_for_serve(_song(_BAR_ALIGNED, time_signature="6/8"))
    assert 15.1 in _times(data)


# ── general beat snap (second pass, same steady 4/4 gate) ─────────────────
# The player draws a card on the NEAREST beat, so a BTC boundary half a beat
# off rounds to the wrong beat (180 Degree Bbm 138.53 s → beat 2 instead of
# the bar line 138.02). These pin that boundaries land on the grid.

def test_half_beat_late_change_snaps_to_the_bar_line():
    changes = [0, 4, 8.5, 10, 12, 16, 20, 24, 26, 28, 32, 36, 40]
    data = maybe_snap_beat4_for_serve(_song(changes))
    assert 8.0 in _times(data) and 8.5 not in _times(data)   # mid-way → bar line, not beat 2
    assert data["beat_snap_meta"]["applied"]


def test_slightly_off_change_snaps_to_nearest_beat():
    changes = [0, 4, 8, 10, 12, 13.3, 16, 20, 24, 28, 32, 36, 40]
    data = maybe_snap_beat4_for_serve(_song(changes))
    assert 13.0 in _times(data)


def test_unsteady_beat_grid_is_not_snapped():
    data = _song([0, 4, 8.5, 10, 12, 16, 20, 24, 26, 28, 32, 36, 40])
    # Rubato: alternate 0.7 s / 1.3 s beats — a grid we cannot trust.
    t, beats = 0.0, []
    for i in range(len(data["beats"])):
        beats.append(t)
        t += 0.7 if i % 2 else 1.3
    data["beats"] = beats
    data["downbeats"] = [beats[i] for i in range(0, len(beats), 4)]
    out = maybe_snap_beat4_for_serve(data)
    assert out["beat_snap_meta"]["reason"] in ("unsteady-beat-grid", "grid-not-steady-4-4")


def test_beat_snap_keeps_user_edits():
    changes = [0, 4, 8.5, 10, 12, 16, 20, 24, 26, 28, 32, 36, 40]
    official = [t for t in changes if t != 8.5]
    data = maybe_snap_beat4_for_serve(_song(changes), only_times=official)
    assert 8.5 in _times(data)


def test_near_midpoint_change_prefers_the_bar_line_over_beat_2():
    # 8.57: 0.43 beat before beat 2, 0.57 after the bar line — the song's
    # changes sit on beats 1 / 3, so the bar line wins (180 Degree Bbm).
    changes = [0, 4, 8.57, 10, 12, 16, 20, 24, 26, 28, 32, 36, 40]
    data = maybe_snap_beat4_for_serve(_song(changes))
    assert 8.0 in _times(data) and 9.0 not in _times(data)


def test_clearly_beat_2_change_stays_on_beat_2():
    # 9.1 is 0.1 beat from beat 2: a real beat-2 change, not ambiguity.
    changes = [0, 4, 9.1, 10, 12, 16, 20, 24, 26, 28, 32, 36, 40]
    data = maybe_snap_beat4_for_serve(_song(changes))
    assert 9.0 in _times(data)
