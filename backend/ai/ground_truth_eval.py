"""Score the AI pipeline against the human ground truth users accumulate.

Every chord chart / lead sheet a user imports (and every hand-corrected
version) is a human answer for one song: which chord sounds on each beat,
where the bar lines are, where each phrase starts. One song at a time it
only fixes that song; collected, it is a test set that says whether a
change to BTC, the beat grid or section detection made things better or
worse, and later a training set. tools/eval_ground_truth.py walks the data
folder and calls the pure functions here.

    chord_agreement(human, ai)        → {root, majmin, exact} time shares
    change_times(chords)              → chord-change onsets
    boundary_f(ref, est, tol)         → {precision, recall, f}
    section_agreement(human, ai, tol) → boundary F + same-type time share
"""

from __future__ import annotations

import bisect
from typing import Dict, List, Optional, Sequence

from chart_import import _pcs, chord_similarity

_STEP = 0.1          # seconds per comparison frame


def _label_at(chords: Sequence[Dict], starts: List[float], t: float) -> Optional[str]:
    k = bisect.bisect_right(starts, t) - 1
    if k < 0:
        return None
    c = chords[k]
    end = c.get("end")
    if end is not None and t >= float(end):
        return None
    name = c.get("chord")
    return None if not name or str(name).upper() == "N" else str(name)


def _sorted(chords: Sequence[Dict]) -> List[Dict]:
    return sorted((c for c in chords or [] if c.get("time") is not None), key=lambda c: float(c["time"]))


def chord_agreement(human: Sequence[Dict], ai: Sequence[Dict], step: float = _STEP) -> Dict:
    """Share of the human version's span where the AI chord has the same
    root / same root + third (maj-min) / same notes. Silence (N) on both
    sides counts as agreement, like MIREX."""
    h, a = _sorted(human), _sorted(ai)
    if not h:
        return {"frames": 0, "root": None, "majmin": None, "exact": None}
    hs, as_ = [float(c["time"]) for c in h], [float(c["time"]) for c in a]
    t0 = hs[0]
    t1 = max(float(c.get("end") or c["time"]) for c in h)
    n = root = majmin = exact = 0
    t = t0
    while t < t1:
        x, y = _label_at(h, hs, t), _label_at(a, as_, t)
        rx, px, _ = _pcs(x)
        ry, py, _ = _pcs(y)
        n += 1
        if rx == ry:
            root += 1
            if chord_similarity(x, y) >= 1.0:
                majmin += 1
            if px == py:
                exact += 1
        t += step
    return {"frames": n, "root": round(root / n, 4), "majmin": round(majmin / n, 4),
            "exact": round(exact / n, 4)}


def change_times(chords: Sequence[Dict], t0: Optional[float] = None, t1: Optional[float] = None) -> List[float]:
    """Onsets where the chord name changes (repeats merged), inside [t0, t1)."""
    out: List[float] = []
    prev = object()
    for c in _sorted(chords):
        name = c.get("chord")
        if name != prev:
            t = float(c["time"])
            if (t0 is None or t >= t0) and (t1 is None or t < t1):
                out.append(t)
        prev = name
    return out


def boundary_f(ref: Sequence[float], est: Sequence[float], tol: float) -> Dict:
    """Greedy one-to-one matching within ±tol (MIREX-style hit rate)."""
    ref, est = sorted(ref), sorted(est)
    if not ref and not est:
        return {"precision": None, "recall": None, "f": None, "ref": 0, "est": 0}
    used = [False] * len(est)
    hits = 0
    for r in ref:
        k = bisect.bisect_left(est, r - tol)
        best = None
        while k < len(est) and est[k] <= r + tol:
            if not used[k] and (best is None or abs(est[k] - r) < abs(est[best] - r)):
                best = k
            k += 1
        if best is not None:
            used[best] = True
            hits += 1
    p = hits / len(est) if est else 0.0
    r = hits / len(ref) if ref else 0.0
    f = 2 * p * r / (p + r) if p + r else 0.0
    return {"precision": round(p, 4), "recall": round(r, 4), "f": round(f, 4), "ref": len(ref), "est": len(est)}


def _type_at(sections: Sequence[Dict], t: float) -> Optional[str]:
    for s in sections:
        if float(s.get("start", 0)) <= t < float(s.get("end", 0)):
            return s.get("type")
    return None


def section_agreement(human: Sequence[Dict], ai: Sequence[Dict], tol: float, step: float = 0.25) -> Dict:
    """Inner boundaries F at ±tol + share of time where the AI section type
    equals the human one (verse / chorus / bridge … as stored)."""
    h = sorted(human or [], key=lambda s: float(s.get("start", 0)))
    a = sorted(ai or [], key=lambda s: float(s.get("start", 0)))
    if not h:
        return {"boundary": boundary_f([], [], tol), "type_share": None}
    t0, t1 = float(h[0].get("start", 0)), float(h[-1].get("end", 0))
    inner = lambda secs: [float(s["start"]) for s in secs[1:] if t0 < float(s["start"]) < t1]
    n = same = 0
    t = t0
    while t < t1:
        n += 1
        same += _type_at(h, t) == _type_at(a, t)
        t += step
    return {"boundary": boundary_f(inner(h), inner(a), tol),
            "type_share": round(same / n, 4) if n else None}


def median_beat(beats: Sequence[float]) -> Optional[float]:
    gaps = sorted(b - a for a, b in zip(beats, beats[1:]) if b > a)
    return gaps[len(gaps) // 2] if gaps else None
