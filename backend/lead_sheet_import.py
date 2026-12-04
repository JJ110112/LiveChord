"""Lead-sheet import for phrase (section) correction.

A chords-over-lyrics sheet ("[Verse 1]" / chord line / lyric line …, as on
chord sites or a screenshot of one) carries the song's FORM — which chords
belong to which section — but no timing. Matching each section's chord run
against the chord timeline the player shows gives every section a start
time, i.e. human-quality phrase boundaries without dragging markers.

    lines_from_boxes(ocr_boxes)  → text (OCR boxes regrouped into lines)
    parse_sheet(text)            → [{label, type, chords[]}]
    align_sections(secs, chords) → [{label, type, start, end, matched}] + summary

Pure functions, no I/O — tests in tests/test_lead_sheet_import.py.
"""

from __future__ import annotations

import re
from typing import Dict, List, Optional, Tuple

from chart_import import chord_similarity, _norm_chord

# Section words → section_detect.SECTION_TYPES keys (EN + 中文 + common abbreviations).
_TYPE_WORDS = [
    (("pre-chorus", "prechorus", "pre chorus", "pre", "導歌", "预副歌", "預副歌"), "pre_chorus"),
    (("chorus", "refrain", "hook", "副歌"), "chorus"),
    (("verse", "主歌"), "verse"),
    (("bridge", "橋段", "桥段"), "bridge"),
    (("intro", "前奏"), "intro"),
    (("outro", "ending", "coda", "尾奏", "結尾", "结尾"), "outro"),
    (("interlude", "instrumental", "solo", "break", "間奏", "间奏"), "instrumental"),
]
_HEADER_RE = re.compile(r"^\s*[\[【(（]?\s*([^\]】)）:：]{1,30}?)\s*[\]】)）]?\s*[:：]?\s*$")

# Alignment scores (per chord change).
_MATCH_BIAS = 0.45
_GAP_SHEET = 0.6       # a sheet chord with no song change (OCR noise, chord the detector merged)
_GAP_SONG = 0.25       # a song change the sheet does not list (repeats, splits) — cheap


def _section_type(label: str) -> Optional[str]:
    low = label.lower()
    for words, t in _TYPE_WORDS:
        if any(w in low for w in words):
            return t
    return None


def lines_from_boxes(boxes: List[Dict]) -> str:
    """OCR boxes → text lines: boxes whose vertical centres are within half
    a typical box height are one line, read left to right."""
    if not boxes:
        return ""
    hs = sorted(b["y1"] - b["y0"] for b in boxes)
    tol = max(4.0, 0.5 * hs[len(hs) // 2])
    rows: List[List[Dict]] = []
    for b in sorted(boxes, key=lambda b: (b["y0"] + b["y1"]) / 2):
        c = (b["y0"] + b["y1"]) / 2
        if rows and abs(c - rows[-1][0]["_c"]) <= tol:
            rows[-1].append({**b, "_c": c})
        else:
            rows.append([{**b, "_c": c}])
    return "\n".join(" ".join(b["text"] for b in sorted(r, key=lambda b: b["x0"])) for r in rows)


def _chord_line(tokens: List[str]) -> Optional[List[str]]:
    """The tokens as chords when the line is a chord line (≥ 70 % chords)."""
    if not tokens:
        return None
    chords = [_norm_chord(t) for t in tokens]
    good = [c for c in chords if c]
    if len(good) / len(tokens) >= 0.7:
        return good
    return None


def parse_sheet(text: str) -> List[Dict]:
    """Sections in order, each with its chord run. Lyric lines are skipped;
    chords before the first header go into an untitled section."""
    sections: List[Dict] = []
    cur: Optional[Dict] = None
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        tokens = line.replace("|", " ").split()
        chords = _chord_line(tokens)
        if chords:
            if cur is None:
                cur = {"label": "", "type": "intro", "chords": []}
                sections.append(cur)
            cur["chords"].extend(chords)
            continue
        m = _HEADER_RE.match(line)
        if m and (line.startswith(("[", "【", "(", "（")) or line.rstrip().endswith((":", "："))
                  or _section_type(m.group(1))):
            label = m.group(1).strip()
            t = _section_type(label)
            if t is None and not line.startswith(("[", "【")):
                continue                      # a lyric line that happens to end with ":"
            t = t or "verse"
            cur = {"label": label, "type": t, "chords": []}
            sections.append(cur)
    out = [s for s in sections if s["chords"]]
    # "[Intro]" again mid-song is the intro riff returning as an interlude.
    for k, s in enumerate(out):
        if k > 0 and s["type"] == "intro":
            s["type"] = "instrumental"
    return out


def _changes(chords: List[Dict]) -> List[Tuple[str, float, float]]:
    """Song chord timeline → change list (name, start, end), repeats merged."""
    out: List[Tuple[str, float, float]] = []
    for c in sorted(chords or [], key=lambda c: float(c.get("time", 0))):
        name = c.get("chord")
        if not name or str(name).upper() == "N":
            continue
        t, e = float(c.get("time", 0)), float(c.get("end") or c.get("time", 0))
        if out and chord_similarity(out[-1][0], name) >= 1.0:
            out[-1] = (out[-1][0], out[-1][1], e)
        else:
            out.append((name, t, e))
    return out


def align_sections(sections: List[Dict], song_chords: List[Dict]) -> Dict:
    """Place each section on the song timeline. Global over the sheet,
    free song lead-in / tail; song changes the sheet omits (repeated bars,
    split cards) are cheap gaps, sheet chords the song lacks cost more."""
    if not sections:
        raise ValueError("no sections with chords found in the sheet")
    song = _changes(song_chords)
    if len(song) < 2:
        raise ValueError("song has no chords to align to")
    seq: List[Tuple[int, str]] = [(k, c) for k, s in enumerate(sections) for c in s["chords"]]
    n, m = len(seq), len(song)
    NEG = float("-inf")
    score = [[NEG] * (m + 1) for _ in range(n + 1)]
    back = [[0] * (m + 1) for _ in range(n + 1)]
    for j in range(m + 1):
        score[0][j] = 0.0
    for i in range(1, n + 1):
        score[i][0] = score[i - 1][0] - _GAP_SHEET
        back[i][0] = 3
        name = seq[i - 1][1]
        for j in range(1, m + 1):
            best, how = score[i - 1][j - 1] + chord_similarity(name, song[j - 1][0]) - _MATCH_BIAS, 1
            v = score[i][j - 1] - _GAP_SONG
            if v > best:
                best, how = v, 2
            v = score[i - 1][j] - _GAP_SHEET
            if v > best:
                best, how = v, 3
            score[i][j], back[i][j] = best, how
    j = max(range(m + 1), key=lambda k: score[n][k])
    i = n
    match: List[Optional[int]] = [None] * n
    while i > 0:
        how = back[i][j]
        if how == 1:
            match[i - 1] = j - 1
            i, j = i - 1, j - 1
        elif how == 2:
            j -= 1
        else:
            i -= 1

    song_end = song[-1][2]
    out: List[Dict] = []
    good = 0
    for k, s in enumerate(sections):
        idx = [match[i] for i, (sk, _) in enumerate(seq) if sk == k and match[i] is not None]
        pairs = [(seq[i][1], song[match[i]][0]) for i, (sk, _) in enumerate(seq) if sk == k and match[i] is not None]
        good += sum(1 for a, b in pairs if chord_similarity(a, b) >= 0.6)
        start = song[idx[0]][1] if idx else None
        out.append({"label": s["label"], "type": s["type"], "start": start,
                    "chords": len(s["chords"]), "matched": len(idx)})
    # sections nothing matched inherit the next placed start (zero length → dropped)
    nxt = song_end
    for sec in reversed(out):
        if sec["start"] is None:
            sec["start"] = nxt
        nxt = sec["start"]
    if out and out[0]["type"] == "intro":
        out[0]["start"] = 0.0
    for a, b in zip(out, out[1:]):
        if b["start"] < a["start"]:
            b["start"] = a["start"]
    for k, sec in enumerate(out):
        sec["end"] = out[k + 1]["start"] if k + 1 < len(out) else round(song_end, 3)
        sec["start"] = round(sec["start"], 3)
        sec["end"] = round(sec["end"], 3)
    placed = [s for s in out if s["end"] - s["start"] > 0.5]
    share = good / n if n else 0.0
    return {
        "sections": placed,
        "summary": {"sections": len(placed), "dropped": len(out) - len(placed),
                    "sheet_chords": n, "match_share": round(share, 3),
                    "confidence": "high" if share >= 0.55 else "medium" if share >= 0.35 else "low"},
    }
