"""Ground-truth scoring: the numbers that say whether an AI change helped.
Each test pins a property a wrong metric would silently break."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ai.ground_truth_eval import boundary_f, change_times, chord_agreement, section_agreement  # noqa: E402


def test_chord_agreement_separates_root_majmin_and_exact():
    # Human hears Cmaj7 then Am; AI says C then A (major). Root agrees all
    # the way, maj-min only on the first half (C vs Cmaj7 share the major
    # third), exact notes nowhere — three different numbers, as intended.
    human = [{"chord": "Cmaj7", "time": 0.0, "end": 2.0}, {"chord": "Am", "time": 2.0, "end": 4.0}]
    ai = [{"chord": "C", "time": 0.0, "end": 2.0}, {"chord": "A", "time": 2.0, "end": 4.0}]
    r = chord_agreement(human, ai)
    assert r["root"] == 1.0
    assert abs(r["majmin"] - 0.5) < 0.03
    assert r["exact"] == 0.0


def test_late_ai_chord_costs_the_late_share():
    # AI changes to G one beat (0.5 s) late out of a 4 s span → 12.5 % wrong.
    human = [{"chord": "C", "time": 0.0, "end": 2.0}, {"chord": "G", "time": 2.0, "end": 4.0}]
    ai = [{"chord": "C", "time": 0.0, "end": 2.5}, {"chord": "G", "time": 2.5, "end": 4.0}]
    assert abs(chord_agreement(human, ai)["root"] - 0.875) < 0.03


def test_change_times_merge_repeats():
    chords = [{"chord": "C", "time": 0}, {"chord": "C", "time": 1}, {"chord": "F", "time": 2}]
    assert change_times(chords) == [0.0, 2.0]


def test_boundary_f_is_one_to_one():
    # Two AI boundaries near one human boundary: only one may count.
    r = boundary_f([10.0], [9.95, 10.05], tol=0.1)
    assert r["recall"] == 1.0 and r["precision"] == 0.5


def test_section_agreement_uses_inner_boundaries_and_types():
    human = [{"type": "verse", "start": 0, "end": 20}, {"type": "chorus", "start": 20, "end": 40}]
    ai = [{"type": "verse", "start": 0, "end": 22}, {"type": "chorus", "start": 22, "end": 40}]
    r = section_agreement(human, ai, tol=3.0)
    assert r["boundary"]["f"] == 1.0                 # 2 s off, inside ±3 s
    assert abs(r["type_share"] - 0.95) < 0.01        # 2 s of 40 labelled wrong
    assert section_agreement(human, ai, tol=1.0)["boundary"]["f"] == 0.0
