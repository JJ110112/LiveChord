"""Verse vs chorus naming in structure-first section refinement.

Users read the A-B phrase strip by name (主歌 / 副歌) to pick what to loop; a
swapped pair sends them to the wrong part of the song. Two failures on human
lead sheets: 180 Degree's chorus repeats longer, so it became the "main loop"
and got called verse; BBG runs one chord loop under the whole song, so every
phrase was verse. These pin the two rules that fix them."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ai.section_refine import _melody_chorus, _order_verse_chorus  # noqa: E402


def _pat(starts, length):
    return {"loop_bars": 8, "occurrences": [{"start": s, "end": s + length} for s in starts]}


def test_first_heard_repeated_phrase_is_the_verse():
    # Loop 0 (longer coverage) is the chorus at 45 / 124 / 167; loop 1 the
    # verse at 20 / 95. Detector votes said the opposite.
    lt = {0: "verse", 1: "chorus"}
    meta = {}
    _order_verse_chorus([_pat([45, 124, 167], 35), _pat([20, 95], 25)], lt, meta)
    assert lt == {0: "chorus", 1: "verse"} and meta["verse_chorus_by_order"]


def test_order_rule_leaves_non_alternating_phrases_alone():
    # A A B B is not verse/chorus alternation (could be two halves of a suite).
    lt = {0: "verse", 1: "bridge"}
    _order_verse_chorus([_pat([0, 30], 30), _pat([60, 90], 30)], lt, {})
    assert lt == {0: "verse", 1: "bridge"}


class _Mel:
    """segment_sim from a table keyed by occurrence start."""
    def __init__(self, table):
        self.t = table

    def segment_sim(self, x, y):
        return 1.0 if x == y else self.t.get((x[0], y[0]), self.t.get((y[0], x[0]), 0.0))


def test_one_loop_song_chorus_is_the_tune_that_keeps_coming_back():
    starts = [0, 20, 40, 60, 80, 100, 120]
    ev = [(s, s + 20, 0) for s in starts]
    sim = {}
    for a in starts[1:]:
        for b in starts[1:]:
            if a < b:
                sim[(a, b)] = 0.5                 # verses: different lyrics, loose match
    for a, b in [(60, 100), (60, 120), (100, 120)]:
        sim[(a, b)] = 0.8                         # the chorus tune
    out = _melody_chorus(ev, {0: "verse", -1: "chorus"}, _Mel(sim), meta := {})
    assert {k[0] for k, t in out.items() if t == "chorus"} == {60, 100, 120}
    assert out[(0, 20)] == "intro"                # nobody sings over the first pass
    assert meta["melody_chorus"]["inner"] > meta["melody_chorus"]["cross"]


def test_no_chorus_when_melodies_do_not_separate():
    starts = [0, 20, 40, 60, 80]
    ev = [(s, s + 20, 0) for s in starts]
    sim = {(a, b): 0.62 for a in starts for b in starts if a < b}   # all alike
    assert _melody_chorus(ev, {0: "verse"}, _Mel(sim), {}) == {}
