"""Harmony timeline (backend/mie/timeline.py): the harmony moves while nobody plays."""

from __future__ import annotations

import os
import sys
from random import Random

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from backend.mie.engine import Engine  # noqa: E402
from backend.mie.events import human_event  # noqa: E402
from backend.mie.fakes import FakeClock, FakeMidiOut  # noqa: E402
from backend.mie.graph import Instrument, Scene  # noqa: E402
from backend.mie.timeline import HarmonyTimeline, parse_chord, parse_steps  # noqa: E402

PAD = {"id": "pad", "src": 0, "dst": 3, "algo": "silence", "prob": 1.0, "after_s": 2.0,
       "lane": "pad", "hold_s": 30, "release_beats": 1.0, "voices": 3, "vel": 50,
       "low": 48, "high": 84, "constraint": "chord"}


def make(timeline: dict, edges=None, seed=1):
    inst = {3: Instrument(3, "Pad", "pad", "fantom", True, 4, 1.0, (40, 88), True)}
    sc = Scene.from_json({"id": "t", "name": "t", "mode": "AMBIENT", "bpm": 120, "beats_per_bar": 4,
                          "key": {"tonic": "C", "mode": "major"},
                          "global": {"prob_scale": 1.0, "restraint": 0.0},
                          "edges": edges if edges is not None else [PAD], "timeline": timeline})
    clk = FakeClock(10.0)
    out = FakeMidiOut(clk)
    eng = Engine(sc, inst, clock=clk, send=out, rng=Random(seed), mode="AMBIENT")
    return eng, clk, out


def run_for(eng, clk, seconds, dt=0.01):
    for _ in range(int(round(seconds / dt))):
        clk.advance(dt)
        eng.step()


def sounding(eng, ch=3):
    return sorted(n for (c, n) in eng.st.active_gen if c == ch)


# ------------------------------------------------------------------ parsing
def test_parse_chord_spellings():
    assert parse_chord("Cmaj7").tones == frozenset({0, 4, 7, 11})
    assert parse_chord("Bbadd9").tones == frozenset({10, 0, 2, 5})
    assert parse_chord("F#m7").root_pc == 6
    assert parse_chord("C/E").tones == frozenset({0, 4, 7})
    assert parse_chord("C6/9").tones == frozenset({0, 2, 4, 7, 9})
    assert parse_chord("G13").tones == frozenset({7, 9, 11, 2, 4, 5})
    assert parse_chord("Hm7") is None
    assert parse_chord("Cxyz") is None


def test_parse_steps_string_reports_what_it_could_not_spell():
    steps, bad = parse_steps("Cmaj7:4 Am9 Fmaj7:2 Qx:4 G6:0.1")
    assert [(s.chord, s.bars) for s in steps] == [("Cmaj7", 4), ("Am9", 4), ("Fmaj7", 2), ("G6", 0.5)]
    assert bad == ["Qx"]


def test_timeline_round_trips_through_the_scene_file():
    tl = {"enabled": True, "idle_s": 5, "order": "walk", "steps": [{"chord": "Am", "bars": 2}]}
    eng, _clk, _out = make(tl)
    d = eng.scene_snapshot().to_dict()
    assert d["timeline"] == {"enabled": True, "idle_s": 5.0, "order": "walk",
                             "steps": [{"chord": "Am", "bars": 2.0}]}
    # a scene without a timeline writes none
    assert "timeline" not in Scene.from_json({"id": "x", "name": "x"}).to_dict()


# ------------------------------------------------------------------ engine
def test_disabled_timeline_changes_nothing():
    eng, clk, out = make({"enabled": False, "idle_s": 0, "steps": "Am:1 F:1"})
    run_for(eng, clk, 6.0)
    assert sounding(eng) == []           # silence lane still waits for a first human note
    assert eng.st.chord is None


def test_unattended_pad_plays_and_follows_the_progression():
    # 120 BPM, 4/4: one bar = 2 s
    eng, clk, out = make({"enabled": True, "idle_s": 0, "steps": "Am:2 Fmaj7:2"})
    run_for(eng, clk, 3.0)
    assert eng.st.chord.name == "Am"
    assert sounding(eng), "the pad should enter with nobody ever having played"
    assert {n % 12 for n in sounding(eng)} <= {9, 0, 4}
    run_for(eng, clk, 3.0)               # past 4 s: Fmaj7
    assert eng.st.chord.name == "Fmaj7"
    run_for(eng, clk, 1.0)
    notes = sounding(eng)
    assert notes and {n % 12 for n in notes} <= {5, 9, 0, 4}
    run_for(eng, clk, 2.0)               # loop back to Am
    assert eng.st.chord.name == "Am"
    assert eng.timeline.changes >= 3


def test_changes_land_on_schedule_without_drift():
    eng, clk, out = make({"enabled": True, "idle_s": 0, "steps": "C:1 G:1"})
    times = []
    eng.event_sink = lambda e: times.append(e["t"]) if e["type"] == "timeline" else None
    run_for(eng, clk, 20.5)
    # each change is seen on the engine's 50 ms tick, but the schedule itself
    # runs from when the previous step BEGAN, so the error never accumulates
    assert len(times) >= 10
    assert all(abs((t - times[0]) - 2.0 * k) <= 0.06 for k, t in enumerate(times))


def test_the_player_takes_the_harmony_back_and_it_waits_idle_s():
    eng, clk, out = make({"enabled": True, "idle_s": 6, "steps": "Am:1 F:1"})
    run_for(eng, clk, 1.0)
    assert eng.timeline.active                       # nobody has played yet
    eng.post(human_event("note_on", clk(), 1, 60, 80))
    eng.step()
    assert not eng.timeline.active
    run_for(eng, clk, 0.5)
    eng.post(human_event("note_off", clk(), 1, 60, 0))
    eng.step()
    run_for(eng, clk, 4.0)
    assert not eng.timeline.active                   # 4.5 s < idle_s
    run_for(eng, clk, 2.0)
    assert eng.timeline.active


def test_holding_a_note_keeps_the_timeline_off():
    eng, clk, out = make({"enabled": True, "idle_s": 1, "steps": "Am:1"})
    eng.post(human_event("note_on", clk(), 1, 60, 80))
    eng.step()
    run_for(eng, clk, 5.0)
    assert not eng.timeline.active


def test_pad_breathes_after_hold_s_while_unattended():
    pad = dict(PAD, hold_s=3, after_s=2.0)
    eng, clk, out = make({"enabled": True, "idle_s": 0, "steps": "Am:100"}, edges=[pad])
    run_for(eng, clk, 2.5)                           # entered on the first bar line
    assert sounding(eng)
    run_for(eng, clk, 6.5)                           # hold ran out (AMBIENT doubles it: 6 s)
    assert sounding(eng) == []
    run_for(eng, clk, 2.5)                           # rested after_s, back in on a bar
    assert sounding(eng)


def test_walk_never_repeats_the_same_step():
    tl = HarmonyTimeline.from_json({"enabled": True, "order": "walk", "steps": "C F G Am"})
    rng = Random(3)
    seen = []
    for _ in range(50):
        tl._advance(rng)
        seen.append(tl.idx)
    assert all(a != b for a, b in zip(seen, seen[1:]))
    assert set(seen) == {0, 1, 2, 3}


def test_set_timeline_from_the_panel_and_undo():
    eng, clk, out = make({})
    st = eng.set_timeline({"steps": "Dm7:2 G7:2 Cmaj7:4 Zz", "enabled": True, "idle_s": 0})
    assert st["text"] == "Dm7:2 G7:2 Cmaj7:4" and st["rejected"] == ["Zz"]
    run_for(eng, clk, 0.5)
    assert eng.st.chord.name == "Dm7"
    assert eng.undo()
    assert eng.timeline.enabled is False and eng.timeline.steps == []
