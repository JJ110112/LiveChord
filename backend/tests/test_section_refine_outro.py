"""The last section of a song, when it has no singing, is heard as the
ending (尾奏), not as a break (間奏) — a break is only a break when music
follows it. The detector labels any vocal-free window 間奏, so the refine
step must relabel the final one (180 Degree: 3:35–3:48 showed 間奏)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ai.section_refine import refine_sections  # noqa: E402

BARS = [i * 2.0 for i in range(40)]


def _sec(t, a, b):
    return {"type": t, "label": t, "start": a, "end": b}


def test_trailing_instrumental_becomes_outro():
    secs = [_sec("verse", 0, 32), _sec("chorus", 32, 64), _sec("instrumental", 64, 78)]
    out, meta = refine_sections(secs, {"bar_seconds": 2.0}, bars=BARS)
    assert out[-1]["type"] == "outro" and out[-1]["label"] == "尾奏"
    assert meta["outro_relabelled"]


def test_mid_song_instrumental_stays_interlude():
    secs = [_sec("verse", 0, 32), _sec("instrumental", 32, 48), _sec("chorus", 48, 78)]
    out, _ = refine_sections(secs, {"bar_seconds": 2.0}, bars=BARS)
    assert out[1]["type"] == "instrumental"
