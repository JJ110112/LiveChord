"""Printed chord symbols on a sheet → timed chords.

OMR engines don't read chord symbols ("Am", "F", "B♭"), so a melody-only
lead sheet got chords guessed from the melody (Gsus2 where the sheet says F).
The symbols are plain printed text: omr_tempo.py OCRs each page and returns
text boxes; homr's MusicXML marks every note and rest with its position on the
same page image (``<!-- imgpos: x, y -->``, kept by score_parser as
``_anchors``). A symbol is matched to the note or rest printed under it and
takes that note's onset time.

Pure functions, no I/O — tested in tests/test_sheet_chords.py.
"""

from __future__ import annotations

import re
from typing import Iterable, List, Optional

# Spellings seen on lead sheets → chord_table.CHORD_INTERVALS suffixes.
_SUFFIX_MAP = {
    "": "", "m": "m", "mi": "m", "min": "m", "-": "m",
    "maj": "", "M": "",
    "7": "7", "9": "9", "11": "11", "13": "13", "6": "6", "5": "",
    "m7": "m7", "mi7": "m7", "min7": "m7", "-7": "m7",
    "m6": "m6", "m9": "m9", "m11": "m11",
    "maj7": "maj7", "M7": "maj7", "Maj7": "maj7", "Δ": "maj7", "Δ7": "maj7", "maj9": "maj9",
    "mM7": "mM7", "m(maj7)": "mM7",
    "sus": "sus4", "sus4": "sus4", "sus2": "sus2", "7sus4": "7sus4", "7sus": "7sus4",
    "add9": "add9", "add2": "add9", "madd9": "madd9", "6/9": "6/9", "69": "6/9",
    "dim": "dim", "°": "dim", "o": "dim", "dim7": "dim7", "°7": "dim7", "o7": "dim7",
    "aug": "aug", "+": "aug", "aug7": "aug7", "+7": "aug7", "7#5": "7#5",
    "m7b5": "m7b5", "ø": "m7b5", "ø7": "m7b5", "m7-5": "m7b5",
    "7b9": "7b9", "7#9": "7#9", "7b5": "7b5", "7#11": "7#11",
}

_TOKEN_RE = re.compile(r"^([A-G])([#♯b♭]?)([^/]*?)(?:/([A-G])([#♯b♭]?))?$")


def _acc(a: str) -> str:
    return {"♯": "#", "♭": "b"}.get(a, a)


def parse_chord_token(text: str) -> Optional[str]:
    """One whitespace-free token → normalised chord name, or None if it isn't
    a chord symbol (lyrics, bar numbers, tempo marks, titles)."""
    t = (text or "").strip().strip(",.;:()[]")
    if not t or len(t) > 12:
        return None
    m = _TOKEN_RE.match(t)
    if not m:
        return None
    root, acc, suffix, bass, bass_acc = m.groups()
    if suffix not in _SUFFIX_MAP:
        return None
    name = root + _acc(acc) + _SUFFIX_MAP[suffix]
    if bass:
        name += "/" + bass + _acc(bass_acc or "")
    return name


def split_box(text: str, x0: float, x1: float) -> List[tuple]:
    """OCR often merges a row of symbols into one box ("F   G   Am"). Split on
    whitespace and give each word the x where its characters start,
    proportionally across the box."""
    out = []
    n = max(1, len(text))
    for m in re.finditer(r"\S+", text or ""):
        out.append((m.group(0), x0 + (x1 - x0) * m.start() / n))
    return out


def place_chords(pages: Iterable[Iterable[dict]], anchors: Iterable[dict],
                 x_offset: float = 12.0, max_gap_frac: float = 0.12,
                 page_heights: Optional[List[float]] = None) -> List[dict]:
    """Timed chord symbols, sorted.

    pages:   per page, OCR boxes {"text", "x0", "y0", "x1", "y1"} (image px)
    anchors: {"page", "time", "x", "y", "staff"} for every note and rest
    A token counts as a chord only when it is a valid symbol AND the nearest
    top-staff note vertically (within ±80 px horizontally) is BELOW it — a
    chord row sits above the staff, a lyric line sits under notes. The time is
    the onset of the top-staff note or rest in that system closest in x to
    the symbol's left edge + ``x_offset`` (symbols start at the notehead).
    """
    by_page: dict = {}
    for a in anchors:
        if a.get("staff", 1) == 1:
            by_page.setdefault(a["page"], []).append(a)

    found = []
    for p, boxes in enumerate(pages):
        staff1 = by_page.get(p, [])
        if not staff1:
            continue
        height = (page_heights[p] if page_heights and p < len(page_heights) else
                  max(a["y"] for a in staff1) * 1.15)
        for b in boxes:
            yc = (b["y0"] + b["y1"]) / 2
            for word, wx in split_box(b.get("text", ""), b["x0"], b["x1"]):
                name = parse_chord_token(word)
                if not name:
                    continue
                near = [a for a in staff1 if abs(a["x"] - (wx + x_offset)) <= 80]
                if not near:
                    continue
                below = min((a["y"] - yc for a in near if a["y"] > yc), default=None)
                above = min((yc - a["y"] for a in near if a["y"] < yc), default=None)
                if below is None or below > max_gap_frac * height:
                    continue
                if above is not None and above < below:
                    continue      # notes right above it: a lyric, not a chord row
                sys_y = yc + below
                system = [a for a in staff1 if abs(a["y"] - sys_y) <= 0.05 * height]
                anchor = min(system, key=lambda a: abs(a["x"] - (wx + x_offset)))
                found.append({"time": anchor["time"], "chord": name})

    found.sort(key=lambda c: c["time"])
    out: List[dict] = []
    for c in found:   # same onset twice (OCR duplicate box) → keep the first
        if out and abs(out[-1]["time"] - c["time"]) < 1e-3:
            continue
        out.append(c)
    return out


def chord_timeline(symbols: List[dict], duration: float) -> List[dict]:
    """[{time, chord}] → [{time, end, chord}] each lasting until the next."""
    out = []
    for i, c in enumerate(symbols):
        end = symbols[i + 1]["time"] if i + 1 < len(symbols) else duration
        if end > c["time"] + 1e-3:
            out.append({"time": round(c["time"], 3), "end": round(end, 3), "chord": c["chord"]})
    return out
