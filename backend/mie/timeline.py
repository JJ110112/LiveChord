"""Harmony timeline: the harmony keeps moving when nobody is playing.

Every lane that can speak without a human (the silence pad, the texture, the
arp shimmering over them) voices `st.chord`, and `st.chord` only ever changes
when the player strikes a chord. Leave the keyboard for an evening and the pad
sits on the last chord they played, all night. This module supplies a slow
chord progression for that stretch, so an unattended set breathes and moves
instead of droning on one chord.

It YIELDS to the player. It only runs while nobody has struck a key for
`idle_s` and nothing of theirs is still ringing; the first note they play hands
the harmony straight back to them, and the lanes release the way they always
do when the human returns. It changes nothing else: no new lane, no new note
path, nothing that bypasses the safety layer. It is a CONTROL source that moves
`st.chord`, nothing more.

Scene JSON (all keys optional except `steps`):

    "timeline": {
      "enabled": false,
      "idle_s": 20,            // 0 = start at once, even before anyone has played
      "order": "loop",         // "loop" in order | "walk" a random next step, never the same twice
      "steps": [{"chord": "Cmaj7", "bars": 4}, {"chord": "Am9", "bars": 4}, ...]
    }

`steps` may also be written as a string, "Cmaj7:4 Am9:4 Fmaj7:2 G6:2", which is
what the panel sends. A chord without ":bars" takes 4 bars.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from random import Random
from typing import Optional

from .harmony import CHORD_MAP, ChordInfo
from .scales import NOTE_NAMES

DEFAULT_BARS = 4.0
MIN_BARS = 0.5
MAX_STEPS = 64

# Spellings a progression is written in that the recognition table does not
# need to name. They stay out of CHORD_MAP on purpose: adding them there would
# change what the engine calls a set of HELD notes.
_EXTRA_SUFFIX: dict[str, tuple[int, ...]] = {
    "add9": (0, 2, 4, 7), "madd9": (0, 2, 3, 7), "M7": (0, 4, 7, 11), "maj": (0, 4, 7),
    "min": (0, 3, 7), "-": (0, 3, 7), "-7": (0, 3, 7, 10), "m11": (0, 3, 5, 7, 10),
    "maj7#11": (0, 4, 6, 7, 11), "6/9": (0, 2, 4, 7, 9), "69": (0, 2, 4, 7, 9),
    "7sus4": (0, 5, 7, 10), "sus": (0, 5, 7), "9sus4": (0, 2, 5, 7, 10),
    "add11": (0, 4, 5, 7), "13": (0, 2, 4, 7, 9, 10), "maj13": (0, 2, 4, 7, 9, 11),
    "m13": (0, 2, 3, 7, 9, 10), "maj9#11": (0, 2, 4, 6, 7, 11),
}
_SUFFIX: dict[str, tuple[int, ...]] = {suf: rel for rel, suf in CHORD_MAP.items()}
_SUFFIX.update(_EXTRA_SUFFIX)

_FLATS = {"Db": "C#", "Eb": "D#", "Gb": "F#", "Ab": "G#", "Bb": "A#", "Cb": "B", "Fb": "E",
          "E#": "F", "B#": "C"}
_ROOT_RE = re.compile(r"^([A-G](?:#|b)?)(.*)$")


def parse_chord(name: str, t: float = 0.0) -> Optional[ChordInfo]:
    """A chord name -> ChordInfo, or None if it is not one we can spell.

    A slash bass ("C/E") is accepted and ignored: the lanes voice from the root
    upward anyway, and a pad does not need its inversion spelled for it.
    """
    s = str(name or "").strip()
    if "/" in s and not s.endswith("6/9"):
        s = s.split("/", 1)[0]
    m = _ROOT_RE.match(s)
    if not m:
        return None
    root_s, suf = m.group(1), m.group(2)
    root_s = _FLATS.get(root_s, root_s)
    if root_s not in NOTE_NAMES:
        return None
    rel = _SUFFIX.get(suf)
    if rel is None:
        return None
    root = NOTE_NAMES.index(root_s)
    return ChordInfo(name=str(name).strip(), root_pc=root, quality=suf,
                     tones=frozenset((root + i) % 12 for i in rel), since_t=t)


@dataclass(slots=True)
class Step:
    chord: str
    bars: float = DEFAULT_BARS

    def to_dict(self) -> dict:
        return {"chord": self.chord, "bars": self.bars}


def parse_steps(raw) -> tuple[list[Step], list[str]]:
    """Steps from a list of dicts or a "Cmaj7:4 Am9:4" string.

    Returns (steps, rejected names). A name the engine cannot spell is reported
    back rather than silently dropped - a progression with a missing chord in
    it is a different progression.
    """
    items: list = []
    if isinstance(raw, str):
        for tok in raw.replace(",", " ").replace("|", " ").split():
            chord, _, bars = tok.partition(":")
            items.append({"chord": chord, "bars": bars or DEFAULT_BARS})
    elif isinstance(raw, list):
        items = raw
    steps, bad = [], []
    for it in items[:MAX_STEPS]:
        if isinstance(it, str):
            it = {"chord": it}
        if not isinstance(it, dict):
            continue
        chord = str(it.get("chord", "")).strip()
        if not chord:
            continue
        if parse_chord(chord) is None:
            bad.append(chord)
            continue
        try:
            bars = float(it.get("bars", DEFAULT_BARS))
        except (TypeError, ValueError):
            bars = DEFAULT_BARS
        steps.append(Step(chord, max(MIN_BARS, bars)))
    return steps, bad


@dataclass
class HarmonyTimeline:
    enabled: bool = False
    idle_s: float = 20.0
    order: str = "loop"
    steps: list[Step] = field(default_factory=list)
    rejected: list[str] = field(default_factory=list)
    # runtime
    active: bool = False
    idx: int = 0
    next_t: Optional[float] = None
    changes: int = 0

    @classmethod
    def from_json(cls, d: Optional[dict]) -> "HarmonyTimeline":
        d = d or {}
        steps, bad = parse_steps(d.get("steps") or [])
        order = str(d.get("order", "loop"))
        return cls(enabled=bool(d.get("enabled", False)),
                   idle_s=max(0.0, float(d.get("idle_s", 20.0))),
                   order=order if order in ("loop", "walk") else "loop",
                   steps=steps, rejected=bad)

    def to_dict(self) -> dict:
        """What a scene file stores: settings only, never the runtime position."""
        return {"enabled": self.enabled, "idle_s": self.idle_s, "order": self.order,
                "steps": [s.to_dict() for s in self.steps]}

    def status(self) -> dict:
        d = self.to_dict()
        cur = self.steps[self.idx].chord if self.steps and self.active else None
        d.update(active=self.active, idx=self.idx, chord=cur, changes=self.changes,
                 rejected=list(self.rejected),
                 text=" ".join(f"{s.chord}:{s.bars:g}" for s in self.steps))
        return d

    # ------------------------------------------------------------------ run
    def should_run(self, st, now: float) -> bool:
        """Nobody at the keys for `idle_s`, and nothing of theirs ringing."""
        if not self.enabled or not self.steps:
            return False
        if st.sounding:
            return False
        if st.last_human_on_t is None:
            return True
        return now - st.last_human_on_t >= self.idle_s

    def _advance(self, rng: Random) -> None:
        n = len(self.steps)
        if n <= 1:
            self.idx = 0
        elif self.order == "walk":
            self.idx = rng.choice([i for i in range(n) if i != self.idx])
        else:
            self.idx = (self.idx + 1) % n

    def tick(self, st, now: float, rng: Random) -> Optional[ChordInfo]:
        """Returns the chord to move to when it is time to change, else None.

        On activation the CURRENT step sounds at once; after that each step
        lasts its own bars from when the previous one began, so the changes do
        not drift late by a tick each time round.
        """
        if not self.should_run(st, now):
            if self.active:
                self.active = False
                self.next_t = None
            return None
        if not self.active:
            self.active = True
            self.idx = min(self.idx, len(self.steps) - 1)
            start = now
        elif self.next_t is not None and now >= self.next_t:
            self._advance(rng)
            start = self.next_t
        else:
            return None
        step = self.steps[self.idx]
        bar_s = st.beat_s * st.beats_per_bar
        self.next_t = start + step.bars * bar_s
        if self.next_t <= now:            # a very late tick: never fire twice at once
            self.next_t = now + step.bars * bar_s
        self.changes += 1
        return parse_chord(step.chord, now)
