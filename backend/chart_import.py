"""Chord-chart import: a typed bar chart → chords timed on the song's beats.

A human chart (e.g. copied from a Chordify grid) knows WHICH chord sits on
WHICH beat but not WHEN; LiveChord's beat grid knows when each beat is but
BTC's chords can be half a beat off. Lining the two up gives chord cards on
the right beats.

Chart text (one or many lines, bars separated by "|"; with no "|" at all,
each line is one bar):

    | Fm7 . Ebm7 . | Db . F7 . | Bbm . Eb . | Ab . Gm C7 |
    | % |                 repeat the previous bar
    | N . . . |           rest (no chord) — also "x", "-" is a continuation

Tokens per bar: one per beat, or fewer when they divide the bar evenly
("Db F7" in 4/4 = two beats each). "." / "-" continue the current chord.

Alignment: the chart becomes one label per beat; the song becomes one BTC
label per beat on a gap-filled copy of its beat grid. A semi-global DP
(every chart beat placed, song intro/outro free) matches them by chord
similarity, so a missed or extra tracker beat or a chart that starts after
the song's intro costs one gap instead of shifting everything after it.

Pure functions, no I/O — tests in tests/test_chart_import.py.
"""

from __future__ import annotations

import bisect
import re
from typing import Dict, List, Optional, Tuple

from chord_table import CHORD_INTERVALS, get_chord_notes, parse_chord, root_to_semitone
from sheet_chords import parse_chord_token

_REST = {"n", "x", "nc", "n.c.", "rest", "𝄽"}
_CONT = {".", "-", "/", "·"}
_SUPERSCRIPT = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻", "0123456789+-")

# DP scores (per beat). A good match must beat both gap costs.
_MATCH_BIAS = 0.45      # sim − bias: exact chord +0.55, unrelated −0.45
# Gaps are expensive: the chart's own beat positions are exact, BTC's are not.
# At 0.7 the DP slipped the chart a beat to agree with BTC chords that run
# late (180 Degree 2:21–2:36, Ab → 142.5 instead of the bar line 141.6);
# ≥ 1.5 keeps one offset unless ~6 beats of strong evidence say otherwise.
_GAP_SONG = 3.0         # a song beat inside the chart span with no chart beat
_GAP_CHART = 3.0        # a chart beat with no song beat (tracker missed it)
_BAR_BONUS = 0.5        # chart bar start on a song downbeat: breaks offset ties
_GOOD_SIM = 0.6         # counts as "matched" in the confidence summary


class ChartError(ValueError):
    pass


# ── parsing ────────────────────────────────────────────────────────────────

def _norm_chord(tok: str) -> Optional[str]:
    t = tok.translate(_SUPERSCRIPT).replace("♯", "#").replace("♭", "b")
    name = parse_chord_token(t)
    if name:
        return name
    # Fall back to the chord table's own suffixes — but only a real one:
    # parse_chord lower-cases the root and get_chord_notes defaults unknown
    # suffixes to major, so "da" / "biseuthae" (lyrics) used to pass as D / B.
    if not t[:1] in "ABCDEFG":
        return None
    root, quality, bass = parse_chord(t)
    if root and quality in CHORD_INTERVALS and (bass is None or re.fullmatch(r"[A-G][#b]?", bass)):
        return t
    return None


def parse_chart(text: str, beats_per_bar: int = 4) -> List[Optional[str]]:
    """Chart text → one entry per beat: chord name, None for a rest.
    Continuation beats repeat the chord. Raises ChartError with a readable
    reason (bar number + token) for anything it cannot read."""
    if beats_per_bar not in (2, 3, 4):
        raise ChartError(f"unsupported beats per bar: {beats_per_bar}")
    text = (text or "").replace("｜", "|").replace("¦", "|")
    if "|" in text:
        raw_bars = [b for b in re.split(r"\|+", text.replace("\n", "|")) if b.strip()]
    else:
        raw_bars = [ln for ln in text.splitlines() if ln.strip()]
    if not raw_bars:
        raise ChartError("empty chart")

    beats: List[Optional[str]] = []
    prev_bar: Optional[List[Optional[str]]] = None
    current: Optional[str] = None
    for n, raw in enumerate(raw_bars, start=1):
        toks = raw.split()
        if toks == ["%"]:
            if prev_bar is None:
                raise ChartError(f"bar {n}: '%' with no bar before it")
            beats.extend(prev_bar)
            current = prev_bar[-1]
            continue
        if beats_per_bar % len(toks):
            raise ChartError(f"bar {n}: {len(toks)} items do not split a {beats_per_bar}-beat bar "
                             f"evenly — use '.' for held beats (\"{raw.strip()}\")")
        per = beats_per_bar // len(toks)
        bar: List[Optional[str]] = []
        for tok in toks:
            low = tok.lower()
            if tok in _CONT:
                val = current
            elif low in _REST:
                val = current = None
            else:
                val = _norm_chord(tok)
                if val is None:
                    raise ChartError(f"bar {n}: cannot read chord '{tok}'")
                current = val
            bar.extend([val] * per)
        beats.extend(bar)
        prev_bar = bar
    return beats


# ── similarity ─────────────────────────────────────────────────────────────

def _pcs(name: Optional[str]) -> Tuple[Optional[int], frozenset, bool]:
    """(root pitch class, pitch-class set, is_minor_third) — None root = no chord."""
    if not name or name.upper() == "N":
        return None, frozenset(), False
    root, quality, _ = parse_chord(name)
    if root is None:
        return None, frozenset(), False
    try:
        r = root_to_semitone(root)
        pcs = frozenset(root_to_semitone(x) % 12 for x in get_chord_notes(name))
    except Exception:
        return None, frozenset(), False
    minor = (r + 3) % 12 in pcs and (r + 4) % 12 not in pcs
    return r, pcs or frozenset([r]), minor


def chord_similarity(a: Optional[str], b: Optional[str]) -> float:
    ra, pa, ma = _pcs(a)
    rb, pb, mb = _pcs(b)
    if ra is None or rb is None:
        return 1.0 if ra is None and rb is None else 0.0
    if ra == rb:
        return 1.0 if ma == mb else 0.6
    j = len(pa & pb) / len(pa | pb)
    return 0.5 * j          # relatives / shared tones get partial credit


# ── song grid ──────────────────────────────────────────────────────────────

def dense_beats(beats: List[float], duration: float) -> List[float]:
    """Gap-filled beat grid covering 0..duration: beats missing inside the
    list (gap ≥ 1.5 periods) are inserted evenly, and the grid is extended
    before the first and after the last beat at the median period."""
    bs = sorted(float(b) for b in beats)
    if len(bs) < 2:
        raise ChartError("song has no beat grid — run 升級節拍 first")
    gaps = sorted(b - a for a, b in zip(bs, bs[1:]) if b > a)
    p = gaps[len(gaps) // 2]
    out = [bs[0]]
    for b in bs[1:]:
        base = out[-1]
        g = b - base
        k = round(g / p)
        if k >= 2 and g >= 1.5 * p:
            out.extend([base + g * i / k for i in range(1, k)])
        out.append(b)
    head = []
    t = out[0] - p
    while t > -0.5 * p:
        head.append(max(t, 0.0))
        t -= p
    tail = []
    t = out[-1] + p
    while t < duration - 0.25 * p:
        tail.append(t)
        t += p
    return head[::-1] + out + tail


def _song_labels(chords: List[Dict], grid: List[float]) -> List[Optional[str]]:
    starts = [float(c["time"]) for c in chords]
    p = (grid[-1] - grid[0]) / max(1, len(grid) - 1)
    labels = []
    for t in grid:
        i = bisect.bisect_right(starts, t + 0.5 * p) - 1   # chord sounding mid-beat
        if i < 0 or float(chords[i].get("end", 1e9)) < t:
            labels.append(None)
        else:
            labels.append(chords[i].get("chord"))
    return labels


# ── alignment ──────────────────────────────────────────────────────────────

def align(chart: List[Optional[str]], song: List[Optional[str]],
          bar_starts: Optional[set] = None, song_downbeats: Optional[set] = None) -> List[Optional[int]]:
    """For each chart beat, the song beat index it lands on (None = the song
    grid has no beat there). Semi-global: song beats before / after the chart
    are free; inside it both kinds of gap cost a fixed penalty. When BTC is
    half a beat off everywhere, chord matching alone cannot pick the offset;
    a chart bar start landing on a song downbeat earns _BAR_BONUS."""
    bar_starts = bar_starts or set()
    song_downbeats = song_downbeats or set()
    n, m = len(chart), len(song)
    NEG = float("-inf")
    # score[i][j]: best with chart[:i] placed and song[:j] consumed
    score = [[NEG] * (m + 1) for _ in range(n + 1)]
    back = [[0] * (m + 1) for _ in range(n + 1)]       # 1 diag, 2 skip song, 3 skip chart
    sim_cache: Dict[Tuple[Optional[str], Optional[str]], float] = {}
    for j in range(m + 1):
        score[0][j] = 0.0                               # free song intro
    for i in range(1, n + 1):
        score[i][0] = score[i - 1][0] - _GAP_CHART
        back[i][0] = 3
        ci = chart[i - 1]
        row, prev = score[i], score[i - 1]
        for j in range(1, m + 1):
            key = (ci, song[j - 1])
            s = sim_cache.get(key)
            if s is None:
                s = sim_cache[key] = chord_similarity(*key)
            bonus = _BAR_BONUS if (i - 1) in bar_starts and (j - 1) in song_downbeats else 0.0
            best, how = prev[j - 1] + s - _MATCH_BIAS + bonus, 1
            v = row[j - 1] - _GAP_SONG
            if v > best:
                best, how = v, 2
            v = prev[j] - _GAP_CHART
            if v > best:
                best, how = v, 3
            row[j], back[i][j] = best, how
    j = max(range(m + 1), key=lambda k: score[n][k])   # free song outro
    i = n
    mapping: List[Optional[int]] = [None] * n
    while i > 0:
        how = back[i][j]
        if how == 1:
            mapping[i - 1] = j - 1
            i, j = i - 1, j - 1
        elif how == 2:
            j -= 1
        else:
            i -= 1
    return mapping


def _times_for(mapping: List[Optional[int]], grid: List[float]) -> List[float]:
    """Song time for every chart beat; unmapped beats are interpolated
    between their mapped neighbours (or extrapolated at the median period)."""
    known = [(i, grid[j]) for i, j in enumerate(mapping) if j is not None]
    if not known:
        raise ChartError("chart could not be placed on this song")
    p = (grid[-1] - grid[0]) / max(1, len(grid) - 1)
    out = []
    ks = [k for k, _ in known]
    for i in range(len(mapping)):
        if mapping[i] is not None:
            out.append(grid[mapping[i]])
            continue
        r = bisect.bisect_left(ks, i)
        if 0 < r < len(ks):
            (i0, t0), (i1, t1) = known[r - 1], known[r]
            out.append(t0 + (t1 - t0) * (i - i0) / (i1 - i0))
        elif r == 0:
            out.append(known[0][1] - (known[0][0] - i) * p)
        else:
            out.append(known[-1][1] + (i - known[-1][0]) * p)
    return out


def import_chart(text: str, chord_data: Dict, beats_per_bar: int = 4) -> Dict:
    """Chart text + a song's chord JSON → {chords, summary}. Does not write."""
    chart = parse_chart(text, beats_per_bar)
    chords = sorted(chord_data.get("chords") or [], key=lambda c: float(c.get("time", 0)))
    duration = max([float(c.get("end") or c.get("time") or 0) for c in chords] or [0.0])
    duration = max(duration, float(chord_data.get("duration") or 0))
    grid = dense_beats(chord_data.get("beats") or [], duration)
    song = _song_labels(chords, grid)
    p0 = (grid[-1] - grid[0]) / max(1, len(grid) - 1)
    song_db = set()
    for d in chord_data.get("downbeats") or []:
        k = bisect.bisect_left(grid, float(d) - 0.3 * p0)
        if k < len(grid) and abs(grid[k] - float(d)) < 0.3 * p0:
            song_db.add(k)
    bar_starts = set(range(0, len(chart), beats_per_bar))
    mapping = align(chart, song, bar_starts, song_db)
    times = _times_for(mapping, grid)
    beat_p = (grid[-1] - grid[0]) / max(1, len(grid) - 1)

    out: List[Dict] = []
    for i, name in enumerate(chart):
        if name is None:
            continue
        if i > 0 and chart[i - 1] == name:
            continue
        out.append({"chord": name, "time": round(times[i], 3)})
    for k, c in enumerate(out):
        nxt = out[k + 1]["time"] if k + 1 < len(out) else None
        if nxt is None:
            # last chord: up to the beat after the chart's last chord beat
            last = max(i for i, n in enumerate(chart) if n is not None)
            nxt = round(times[last] + beat_p, 3)
        c["end"] = nxt
    # a rest between two chords ends the earlier one at the rest
    for i, name in enumerate(chart):
        if name is None and i > 0 and chart[i - 1] is not None:
            t = round(times[i], 3)
            for c in out:
                if c["time"] < t < c["end"]:
                    c["end"] = t

    placed = [i for i, j in enumerate(mapping) if j is not None]
    matched = sum(1 for i in placed if chart[i] is not None
                  and chord_similarity(chart[i], song[mapping[i]]) >= _GOOD_SIM)
    with_chord = sum(1 for i in placed if chart[i] is not None)
    share = matched / with_chord if with_chord else 0.0
    summary = {
        "chart_beats": len(chart),
        "chart_bars": len(chart) // beats_per_bar,
        "chords": len(out),
        "placed_beats": len(placed),
        "unplaced_beats": len(chart) - len(placed),
        "match_share": round(share, 3),
        "start": out[0]["time"] if out else None,
        "end": out[-1]["end"] if out else None,
        "confidence": "high" if share >= 0.6 else "medium" if share >= 0.4 else "low",
    }
    # Bar lines the chart implies, in song time — ground truth for the
    # downbeat grid (kept with the saved version, see ground_truth_eval).
    bar_times = [round(times[i], 3) for i in range(0, len(chart), beats_per_bar)]
    return {"chords": out, "summary": summary, "bar_times": bar_times}
