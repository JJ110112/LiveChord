"""Verses / choruses that come back with small chord changes are still the
same phrase. The exact loop finder only matches identical chord sequences, so
a song like 180 Degree (Dbm7/Gb7 Bmaj7 … then Dbm7 Bmaj7/Emaj7 …) got zero
loops and section boundaries fell on fixed windows — 0 boundary hits against
the imported lead sheet. Fuzzy repeats must find those phrases, and must stay
out of the way (and out of the loop UI) when exact loops already explain the
song."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ai.progression_pattern import analyze_progression  # noqa: E402
from ai.section_refine import refine_sections  # noqa: E402

BAR = 2.0


def _song(names):
    return [{"chord": c, "time": i * BAR, "end": (i + 1) * BAR} for i, c in enumerate(names)]


INTRO = ["C", "C"]
VERSE = ["C", "Em", "F", "G", "Am", "Dm", "Bb", "G"]
CHORUS = ["F", "G", "Em", "A", "Dm", "G", "C", "E"]
# Second pass: one chord changes quality (same root), one is a different chord.
VERSE2 = ["C", "Em", "Fm", "G", "Am", "F", "Bb", "G"]
CHORUS2 = ["F", "G", "E", "A", "Dm", "G", "Am", "E"]
VARIED = INTRO + VERSE + CHORUS + VERSE2 + CHORUS2 + ["C", "C"]


def _analyze(names):
    bars = [i * BAR for i in range(len(names) + 1)]
    return analyze_progression(_song(names), key="C", bars=bars, bpm=120), bars


def test_varied_repeats_are_found_at_phrase_starts():
    a, _ = _analyze(VARIED)
    assert a["explained"] < 0.3          # the exact finder alone misses the form
    # The main repeat lines up with the verse, not slid into the intro: a
    # window that drags in mismatching bars must lose to the aligned one.
    main = a["repeats"][0]["occurrences"]
    assert [o["start"] for o in main] == [2 * BAR, 18 * BAR]
    # The progression-loop UI keeps showing exact loops only.
    assert not any(p.get("fuzzy") for p in a["patterns"])


def test_exact_loop_song_gets_no_fuzzy_repeats():
    a, _ = _analyze(["C", "G", "Am", "F"] * 10)
    assert a["explained"] >= 0.3
    assert "repeats" not in a


def test_refine_builds_sections_from_repeats():
    a, bars = _analyze(VARIED)
    end = len(VARIED) * BAR
    # Detector windows finer than the phrases (2 bars each), as on 180 Degree.
    junk = [{"type": "verse", "label": "verse", "start": t, "end": min(t + 2 * BAR, end)}
            for t in range(0, int(end), int(2 * BAR))]
    out, meta = refine_sections(junk, a, bars=bars, chords=_song(VARIED))
    assert meta["fuzzy_repeats"] and meta.get("mode") == "structure-first"
    inner = {round(s["start"], 2) for s in out[1:]}
    # Verse + chorus repeat as one 16-bar unit, so chords alone place the
    # phrase starts after the intro; the verse/chorus split inside the unit
    # is not decidable from chord repetition.
    assert {2 * BAR, 18 * BAR} <= inner
