"""Serve-time snap of early beat-4 chord changes onto the bar line (4/4).

BTC boundaries in steady 4/4 pop often arrive up to a beat early, so a
change heard on the next bar line is detected on beat 4 of the bar before:
180 Degree (BEN) has Cm7 at 36.94 s, 0.10 s after beat 4 (36.84) and 0.78 s
before the bar line (37.72) where it is heard. 20 of its 94 changes sit on
beat 4, while human charts of the song change on beats 1 and 3. The card
then lights up a beat early and the bar grid draws it in the wrong bar.

Rule (conservative, song-gated):
  * only 4/4 (no 3/4 / 6/8 / 12/8 label) with 4-beat bars dominant;
  * only songs whose changes are clearly bar / half-bar aligned: ≥ 60 % of
    changes land on beat 1 or 3 — elsewhere beat-4 changes may be the style;
  * a change on beat 4 moves to the following bar line when the chord still
    lasts ≥ 1 beat after the move (a one-beat push into the next chord, e.g.
    "Ab . Gm C7 |", is left alone because moving it would erase it);
  * the previous chord's end follows the moved start; the first chord and
    the song's last end never move;
  * ``only_times``: when serving a user's edited version, only boundaries
    still equal to an official BTC boundary move — user edits are kept.

Non-destructive: mutates only the response payload. Stamps
``beat4_snap_meta``.
"""

import bisect
from typing import Dict, List, Optional

_BAR_BEATS = 4
_MIN_FULL_BAR_SHARE = 0.60
_MIN_STRONG_BEAT_SHARE = 0.60     # changes on beat 1 or 3
_MIN_BEATS_AFTER_MOVE = 1.0
# > 25 % of changes on beat 4 → the push is the style (funk / jam tracks top
# the library scan), not a detector lead; 180 Degree sits at 21 %.
_MAX_BEAT4_SHARE = 0.25
# Gate passed ⇒ ≥ 60 % of changes are on beat 1 / 3, so a boundary near the
# midpoint goes to the strong side (180 Degree Bbm 138.53: bar line 138.02 is
# 0.57 beat away, beat 2 is 0.43 — Chordify and the ear both say bar line).
_STRONG_BIAS_BEATS = 0.20
_MIN_STEADY_BEAT_SHARE = 0.90     # beats within ±10 % of the median gap, for the general beat snap
_NON_DUPLE_METERS = ("3/4", "6/8", "12/8", "9/8", "6/4")


def _median(xs: List[float]) -> float:
    s = sorted(xs)
    return s[len(s) // 2] if s else 0.0


def snap_beat4_changes(chord_data: Dict, only_times: Optional[List[float]] = None) -> Dict:
    res = {"applied": False, "reason": "", "moved": 0, "beat4_changes": 0, "examples": []}
    ts = chord_data.get("time_signature")
    if isinstance(ts, str) and ts.strip() in _NON_DUPLE_METERS:
        res["reason"] = "non-duple-meter"
        return res
    beats = [float(b) for b in (chord_data.get("beats") or [])]
    downbeats = [float(d) for d in (chord_data.get("downbeats") or [])]
    chords = chord_data.get("chords") or []
    if len(beats) < 16 or len(downbeats) < 4 or len(chords) < 8:
        res["reason"] = "too-little-data"
        return res
    beat_sec = _median([b - a for a, b in zip(beats, beats[1:]) if b > a])
    if beat_sec <= 0:
        res["reason"] = "bad-beat-grid"
        return res

    def nearest(t: float) -> int:
        j = bisect.bisect_left(beats, t)
        return min((k for k in (j - 1, j) if 0 <= k < len(beats)), key=lambda k: abs(beats[k] - t))

    db_idx = sorted({nearest(d) for d in downbeats if abs(beats[nearest(d)] - d) < 0.3 * beat_sec})
    gaps = [b - a for a, b in zip(db_idx, db_idx[1:])]
    if not gaps or sum(1 for g in gaps if g == _BAR_BEATS) / len(gaps) < _MIN_FULL_BAR_SHARE:
        res["reason"] = "not-steady-4-beat-bars"
        return res

    def bar_pos(bi: int) -> Optional[int]:
        k = bisect.bisect_right(db_idx, bi) - 1
        if k < 0:
            return None
        return bi - db_idx[k]

    positions = []
    for c in chords[1:]:
        bi = nearest(float(c["time"]))
        positions.append((bi, bar_pos(bi)))
    known = [p for _, p in positions if p is not None and p < _BAR_BEATS]
    strong = sum(1 for p in known if p in (0, 2)) / len(known) if known else 0.0
    res["strong_beat_share"] = round(strong, 3)
    res["beat4_changes"] = sum(1 for p in known if p == 3)
    if strong < _MIN_STRONG_BEAT_SHARE:
        res["reason"] = "changes-not-bar-aligned"
        return res
    res["grid_ok"] = True      # steady 4/4, bar-aligned changes → beat snap may run
    if known and res["beat4_changes"] / len(known) > _MAX_BEAT4_SHARE:
        res["reason"] = "too-many-beat4-changes"
        return res

    keep = sorted(float(t) for t in only_times) if only_times is not None else None

    def untouched(t: float) -> bool:
        if keep is None:
            return True
        j = bisect.bisect_left(keep, t)
        return any(0 <= k < len(keep) and abs(keep[k] - t) < 0.02 for k in (j - 1, j))

    db_set = set(db_idx)
    for i, (bi, pos) in enumerate(positions, start=1):
        if pos != 3 or (bi + 1) not in db_set:
            continue
        c, prev = chords[i], chords[i - 1]
        t = float(c["time"])
        if not untouched(t):
            continue
        bar_line = beats[bi + 1]
        end = float(c.get("end") or (chords[i + 1]["time"] if i + 1 < len(chords) else 0))
        if end - bar_line < _MIN_BEATS_AFTER_MOVE * beat_sec:
            continue
        c["time"] = round(bar_line, 3)
        if prev.get("end") is not None and abs(float(prev["end"]) - t) < 0.02:
            prev["end"] = round(bar_line, 3)
        res["moved"] += 1
        if len(res["examples"]) < 5:
            res["examples"].append({"chord": c.get("chord"), "from": round(t, 3), "to": round(bar_line, 3)})

    res["applied"] = res["moved"] > 0
    res["reason"] = "snapped-beat4-to-bar-line" if res["applied"] else "nothing-to-move"
    return res


def snap_steady_beats(chord_data: Dict, only_times: Optional[List[float]] = None) -> Dict:
    """Second pass for the same steady 4/4 songs: pull every BTC boundary
    onto the beat grid (within ~half a beat, preferring the bar line / beat 3
    when a boundary sits mid-way). The player places cards on the nearest
    beat, so a boundary 0.5 beat off rounds to the wrong side — 180 Degree
    Bbm 138.53 s (bar line 138.02) drew on beat 2, Ab 141.18 (bar 141.60) on
    the previous beat 4. beat_density_regularizer has the same snap but only
    runs it when it rebuilds a messy grid; steady grids were skipped."""
    from beat_density_regularizer import snap_chords_to_beats
    res = {"applied": False, "reason": "", "moved": 0}
    beats = [float(b) for b in chord_data.get("beats") or []]
    gaps = [b - a for a, b in zip(beats, beats[1:]) if b > a]
    beat_sec = _median(gaps)
    if beat_sec <= 0:
        res["reason"] = "bad-beat-grid"
        return res
    # Share of beats near the typical gap — robust to a fermata / final
    # ritardando (180 Degree: one 5 s gap at the end gave cv 0.30, yet 98.7 %
    # of its beats are within 10 % of 0.90 s).
    steady = sum(1 for g in gaps if abs(g - beat_sec) <= 0.10 * beat_sec) / len(gaps)
    res["steady_beat_share"] = round(steady, 3)
    if steady < _MIN_STEADY_BEAT_SHARE:
        res["reason"] = "unsteady-beat-grid"
        return res
    chords, moved = snap_chords_to_beats(chord_data.get("chords") or [], beats, beat_sec,
                                         only_times=only_times, bars=chord_data.get("downbeats") or [],
                                         strong_bias=_STRONG_BIAS_BEATS)
    chord_data["chords"] = chords
    res.update(applied=moved > 0, moved=moved, reason="snapped-to-beats" if moved else "already-on-beats")
    return res


def maybe_snap_beat4_for_serve(chord_data: Dict, only_times: Optional[List[float]] = None) -> Dict:
    try:
        meta = snap_beat4_changes(chord_data, only_times)
        chord_data["beat4_snap_meta"] = meta
        already = (chord_data.get("beat_density_meta") or {}).get("chords_snapped") is not None
        if meta.get("grid_ok") and not already:
            chord_data["beat_snap_meta"] = snap_steady_beats(chord_data, only_times)
        else:
            chord_data["beat_snap_meta"] = {"applied": False,
                                            "reason": "density-step-snapped" if already else "grid-not-steady-4-4"}
    except Exception as exc:   # never break serving
        chord_data["beat4_snap_meta"] = {"applied": False, "reason": f"error: {exc}"}
    return chord_data
