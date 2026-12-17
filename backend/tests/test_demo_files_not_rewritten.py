"""Demo songs' melody JSONs are git-tracked: reading them must not rewrite them.

The server finalizes melody caches on read (schema v2, note continuity) and
writes the result back. For a shipped demo song that left a modified tracked
file on the NUC after the first play, and deploy_nuc.ps1 refuses to pull over
modified tracked files — every later deploy was blocked until someone
restored the file by hand. Library songs must keep the write-back (it is how
old caches get upgraded once instead of on every request).
"""

import json
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import ai_api  # noqa: E402
import chord_cache  # noqa: E402

STALE = {"path": "__demo/x", "melody": [
    {"start": 0.0, "end": 0.5, "note": "C4", "midi": 60, "confidence": 0.9},
    {"start": 0.6, "end": 1.0, "note": "D4", "midi": 62, "confidence": 0.9},
]}


@pytest.fixture
def dirs(tmp_path, monkeypatch):
    demo = tmp_path / "demo_chords"
    demo.mkdir()
    monkeypatch.setattr(chord_cache, "DEMO_CHORDS_DIR", demo)
    mel = tmp_path / "melodies"
    mel.mkdir()
    return demo, mel


def _stale_file(mel, h):
    f = mel / f"{h}.json"
    f.write_text(json.dumps(STALE), encoding="utf-8")
    return f


def test_demo_melody_is_served_finalized_but_left_untouched(dirs):
    demo, mel = dirs
    (demo / "demo0000aaaa.json").write_text("{}", encoding="utf-8")
    f = _stale_file(mel, "demo0000aaaa")
    before = f.read_bytes()

    served = ai_api._read_finalized_melody_cache(f, song_hash="demo0000aaaa")

    assert served != STALE, "the response should still be the finalized form"
    assert f.read_bytes() == before, "a git-tracked demo melody was rewritten"


def test_library_melody_is_still_upgraded_in_place(dirs):
    _demo, mel = dirs
    f = _stale_file(mel, "libr0000bbbb")
    before = f.read_bytes()

    ai_api._read_finalized_melody_cache(f, song_hash="libr0000bbbb")

    assert f.read_bytes() != before
