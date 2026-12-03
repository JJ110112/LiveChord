"""Half-bar downbeat cleanup: a tracker that marks a bar every two beats
for a stretch of a 4/4 song makes the player draw false bar lines inside
chords and lets the splitter cut cards at half bars. These tests pin what
must be merged and — just as important — what must be left alone."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from half_bar_downbeat_cleaner import maybe_clean_for_serve  # noqa: E402


def _song(gaps, beat_sec=1.0, chord_beats=None, **extra):
    """Build beats[] and downbeats[] from a list of beats-per-bar gaps."""
    n = sum(gaps) + 1
    beats = [i * beat_sec for i in range(n)]
    pos, downbeats = 0, [0.0]
    for g in gaps:
        pos += g
        downbeats.append(pos * beat_sec)
    if chord_beats is None:
        chord_beats = list(range(0, n - 1, 4))
    chords = [{"time": b * beat_sec, "chord": "C"} for b in chord_beats]
    return {"beats": beats, "downbeats": downbeats, "chords": chords, **extra}


def _bar_lengths(data):
    db = data["downbeats"]
    return [round(b - a) for a, b in zip(db, db[1:])]


def test_even_half_bar_run_becomes_full_bars_and_keeps_phase():
    # 4 4 | 2 2 2 2 | 4 4 4 4: the four half bars are two real bars; the
    # following 4-beat grid must keep its downbeats (phase unchanged).
    data = maybe_clean_for_serve(_song([4, 4, 2, 2, 2, 2, 4, 4, 4, 4]))
    assert _bar_lengths(data) == [4, 4, 4, 4, 4, 4, 4, 4]
    assert data["half_bar_downbeat_meta"]["dropped"] == 2


def test_odd_run_puts_leftover_half_bar_where_chord_changes_agree():
    # 4 4 | 2 2 2 | 4 4 4 4 4: one 2-beat bar must remain. Chords change on
    # beats 8, 10, 14 — so the real bar starts at 10, the leftover half bar
    # is at the START of the run (8→10).
    chords = [0, 4, 8, 10, 14, 18, 22, 26, 30]
    data = maybe_clean_for_serve(_song([4, 4, 2, 2, 2, 4, 4, 4, 4, 4], chord_beats=chords))
    assert _bar_lengths(data) == [4, 4, 2, 4, 4, 4, 4, 4, 4]
    assert data["half_bar_downbeat_meta"]["runs"][0]["choice"] == "leftover-start"


def test_single_two_beat_bar_is_kept():
    # One 2/4 bar (or pickup) in a 4/4 song is real music, not tracker noise.
    gaps = [4, 4, 4, 2, 4, 4, 4, 4]
    data = maybe_clean_for_serve(_song(gaps))
    assert _bar_lengths(data) == gaps
    assert data["half_bar_downbeat_meta"]["applied"] is False


def test_song_whose_bar_is_really_two_beats_is_untouched():
    # A 2/4 march has mostly 2-beat bars; 4 is not the song's bar, so the
    # cleaner must not halve its bar count.
    gaps = [2] * 12 + [4]
    data = maybe_clean_for_serve(_song(gaps))
    assert _bar_lengths(data) == gaps
    assert data["half_bar_downbeat_meta"]["reason"] == "not-steady-4-beat-bars"


def test_compound_meter_is_skipped():
    # 6/8 downbeats are owned by meter_regularizer (half-bar pulses there
    # are dotted-quarter beats, not errors).
    gaps = [4, 4, 2, 2, 4, 4, 4, 4]
    data = maybe_clean_for_serve(_song(gaps, time_signature="6/8"))
    assert _bar_lengths(data) == gaps
    assert data["half_bar_downbeat_meta"]["reason"] == "non-duple-meter"
