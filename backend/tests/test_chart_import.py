"""Chord-chart import: a typed bar chart must land on the song's beat grid
where the chart says, even when BTC's own chords are late, early or missing
— that is the whole point of importing a human chart."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chart_import import ChartError, import_chart, parse_chart  # noqa: E402


def _song(chords_at, n_beats=48, first_beat=2.0, beat=1.0):
    """Beat grid starting at `first_beat`; BTC chords given as (name, start)."""
    beats = [first_beat + i * beat for i in range(n_beats)]
    end = beats[-1] + beat
    chords = [{"chord": n, "time": t, "end": (chords_at[k + 1][1] if k + 1 < len(chords_at) else end)}
              for k, (n, t) in enumerate(chords_at)]
    return {"beats": beats, "downbeats": beats[::4], "chords": chords}


def _times(res):
    return [(c["chord"], c["time"]) for c in res["chords"]]


def test_parse_dots_split_and_repeat():
    beats = parse_chart("| Fm7 . Ebm7 . | Db F7 | % | N . . . |")
    assert beats == ["Fm7", "Fm7", "Ebm7", "Ebm7", "Db", "Db", "F7", "F7",
                     "Db", "Db", "F7", "F7", None, None, None, None]


def test_parse_rejects_uneven_bar_with_reason():
    with pytest.raises(ChartError, match="bar 1"):
        parse_chart("| C F G |")      # 3 items in 4/4 is ambiguous


def test_parse_rejects_unknown_chord():
    with pytest.raises(ChartError, match="Hm7"):
        parse_chart("| C . . . | Hm7 . . . |")


def test_chart_starts_after_song_intro():
    # Song: 8 beats of intro (C), then the chart's progression. The chart
    # must be placed after the intro, on the beat where Am really starts.
    song = _song([("C", 2.0), ("Am", 10.0), ("F", 14.0), ("G", 18.0), ("C", 22.0)])
    res = import_chart("| Am . . . | F . . . | G . . . | C . . . |", song)
    assert _times(res)[:2] == [("Am", 10.0), ("F", 14.0)]
    assert res["summary"]["confidence"] == "high"


def test_chart_wins_over_late_btc_boundaries():
    # BTC heard every change half a beat late (10.5, 14.5 ...). The chart is
    # bar-aligned; the import must put the changes on the bar lines.
    song = _song([("C", 2.0), ("Am", 10.5), ("F", 14.5), ("G", 18.5), ("C", 22.5)])
    res = import_chart("| C . . . | C . . . | Am . . . | F . . . | G . . . | C . . . |", song)
    assert ("Am", 10.0) in _times(res) and ("F", 14.0) in _times(res)


def test_chart_beat_positions_override_btc_mid_bar():
    # A change BTC missed entirely (Gm on beat 3) still appears from the chart.
    song = _song([("Ab", 2.0), ("Fm", 6.0), ("Db", 10.0), ("Eb", 14.0)])
    res = import_chart("| Ab . Gm C7 | Fm . . . | Db . . . | Eb . . . |", song)
    assert ("Gm", 4.0) in _times(res) and ("C7", 5.0) in _times(res)


def test_song_without_beats_is_refused():
    with pytest.raises(ChartError):
        import_chart("| C . . . |", {"beats": [], "chords": [{"chord": "C", "time": 0, "end": 4}]})


def test_dense_grid_fills_long_gap_in_order():
    # A fermata / missed stretch (5 s with no beats) gets evenly spaced beats,
    # and the grid stays strictly increasing (it once doubled back: 222.5 → 215).
    from chart_import import dense_beats
    beats = [float(i) for i in range(10)] + [15.0, 16.0, 17.0]
    g = dense_beats(beats, 20.0)
    assert all(b > a for a, b in zip(g, g[1:]))
    assert [10.0, 11.0, 12.0, 13.0, 14.0] == [round(x, 3) for x in g if 9 < x < 15]
