"""簡化 chord names: triad family only, slash bass dropped.

Python twin of frontend/js/utils.js `simplifyChord` — keep the two in step.
"""
import re

_CHORD_RE = re.compile(r"^([A-G][b#]?)(.*?)(?:/([A-G][b#]?))?$")


def simplify_chord(chord: str) -> str:
    if not chord or not isinstance(chord, str):
        return chord or ""
    m = _CHORD_RE.match(chord)
    if not m:
        return chord  # "N" and anything unparseable pass through
    s = m.group(2) or ""
    if re.match(r"(?i)^(m7b5|m7-5|ø|hdim)", s) or re.match(r"^(dim|°|o(?![a-z]))", s):
        q = "dim"
    elif re.match(r"^(aug|\+)", s):
        q = "aug"
    elif re.match(r"^(maj|M)", s):
        q = ""
    elif re.match(r"^(m|min|-)", s):
        q = "m"
    elif "sus2" in s:
        q = "sus2"
    elif "sus" in s:
        q = "sus4"
    else:
        q = ""
    return m.group(1) + q
