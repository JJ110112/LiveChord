"""Serve-time cleanup of half-bar downbeats in 4/4 songs.

Beat trackers (beat_this included) sometimes mark a downbeat every two
beats for a stretch of an otherwise steady 4/4 song — e.g. 180 Degree
(BEN): gaps 4 4 2 2 2 2 2 2 2 2 2 4 4 4 … . Every consumer of
``downbeats[]`` then sees twice as many bars there: bar lines inside a
4-beat chord, the splitter cutting cards at half bars, the bar grid of the
overview layout putting two half bars where one bar belongs.

bar_phase_corrector only replaces the whole grid when the song-wide
alignment improves, so a local half-bar run survives it. This pass is local
and conservative:

  * only when 4-beat bars are clearly the song's bar (≥ 60 % of gaps) and
    the meter is not marked 3/4 / 6/8 / 12/8;
  * only runs of ≥ 2 consecutive 2-beat gaps are touched (a single 2-beat
    bar can be a real 2/4 bar or pickup, so it stays);
  * an even run drops every other interior downbeat so both anchors keep
    their 4-beat phase; an odd run must leave one 2-beat bar, at the start or
    the end — the side whose kept downbeats hit more chord changes wins
    (tie → the leftover goes at the end, keeping the preceding grid's phase).

Non-destructive: mutates only the response payload, never on-disk data.
Always stamps ``half_bar_downbeat_meta``.
"""

from typing import Dict, List, Optional

_BAR_BEATS = 4
_MIN_FULL_BAR_SHARE = 0.60
_MIN_RUN = 2
_BEAT_SNAP_FRACTION = 0.30   # downbeat must sit within 30 % of a beat gap of a beat
_CHORD_HIT_TOL_SEC = 0.12
_NON_DUPLE_METERS = ("3/4", "6/8", "12/8", "9/8", "6/4")


def _meter(chord_data: Dict) -> str:
    ts = chord_data.get("time_signature")
    if isinstance(ts, str):
        return ts.strip()
    return ""


def _beat_indices(beats: List[float], downbeats: List[float]) -> Optional[List[int]]:
    if len(beats) < 2:
        return None
    gaps = sorted(b - a for a, b in zip(beats, beats[1:]) if b > a)
    if not gaps:
        return None
    tol = gaps[len(gaps) // 2] * _BEAT_SNAP_FRACTION
    out: List[int] = []
    j = 0
    for d in downbeats:
        while j + 1 < len(beats) and abs(beats[j + 1] - d) <= abs(beats[j] - d):
            j += 1
        if abs(beats[j] - d) > tol:
            return None
        if out and j <= out[-1]:
            continue          # duplicate / out-of-order downbeat
        out.append(j)
    return out


def _hits(times: List[float], changes: List[float]) -> int:
    return sum(1 for t in times if any(abs(t - c) <= _CHORD_HIT_TOL_SEC for c in changes))


def clean_half_bar_downbeats(chord_data: Dict) -> Dict:
    beats = [float(b) for b in (chord_data.get("beats") or [])]
    downbeats = [float(d) for d in (chord_data.get("downbeats") or [])]
    res = {"applied": False, "reason": "", "dropped": 0, "runs": []}
    if _meter(chord_data) in _NON_DUPLE_METERS:
        res["reason"] = "non-duple-meter"
        return res
    if len(downbeats) < 4 or len(beats) < 8:
        res["reason"] = "too-few-beats"
        return res
    idx = _beat_indices(beats, downbeats)
    if idx is None or len(idx) < 4:
        res["reason"] = "downbeats-off-beat-grid"
        return res
    gaps = [b - a for a, b in zip(idx, idx[1:])]
    full_share = sum(1 for g in gaps if g == _BAR_BEATS) / len(gaps)
    res["full_bar_share"] = round(full_share, 3)
    if full_share < _MIN_FULL_BAR_SHARE:
        res["reason"] = "not-steady-4-beat-bars"
        return res

    half = _BAR_BEATS // 2
    changes = [float(c.get("time", 0)) for c in (chord_data.get("chords") or [])[1:]]
    drop = set()
    k = 0
    while k < len(gaps):
        if gaps[k] != half:
            k += 1
            continue
        s = k
        while k < len(gaps) and gaps[k] == half:
            k += 1
        r = k - s                       # run covers idx[s] .. idx[s + r]
        if r < _MIN_RUN:
            continue
        interior = list(range(s + 1, s + r))
        keep_a = [p for p in interior if (p - s) % 2 == 0]   # leftover (odd r) at end
        drop_a = [p for p in interior if (p - s) % 2 == 1]
        choice, dropped = "even" if r % 2 == 0 else "leftover-end", drop_a
        if r % 2 == 1:
            keep_b = [p for p in interior if (p - s) % 2 == 1]   # leftover at start
            drop_b = [p for p in interior if (p - s) % 2 == 0]
            hits_a = _hits([beats[idx[p]] for p in keep_a], changes)
            hits_b = _hits([beats[idx[p]] for p in keep_b], changes)
            if hits_b > hits_a:
                choice, dropped = "leftover-start", drop_b
        drop.update(dropped)
        res["runs"].append({
            "start": round(beats[idx[s]], 3),
            "end": round(beats[idx[s + r]], 3),
            "half_bars": r,
            "choice": choice,
        })

    if not drop:
        res["reason"] = "no-half-bar-run"
        return res
    res["applied"] = True
    res["reason"] = "merged-half-bar-runs"
    res["dropped"] = len(drop)
    res["downbeats_after"] = [beats[i] for p, i in enumerate(idx) if p not in drop]
    return res


def maybe_clean_for_serve(chord_data: Dict) -> Dict:
    res = clean_half_bar_downbeats(chord_data)
    after = res.pop("downbeats_after", None)
    chord_data["half_bar_downbeat_meta"] = res
    if res["applied"] and after:
        chord_data["downbeats"] = after
    return chord_data
