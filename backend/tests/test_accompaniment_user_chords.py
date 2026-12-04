"""The AI accompaniment must play the chords the player shows.

When a user has hand-corrected a song, the player shows their version, but
the accompaniment used to be generated from the AI chord file: under an
edited Bbm that starts 0.44 s later, the left hand already played the Bb
root while the card still said B. The endpoint now takes the shown version,
generates from that user's chords, and keys its cache by their content so a
later edit regenerates instead of serving the old chords' accompaniment.
"""
import json
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import ai_api  # noqa: E402
import ai.accompaniment_generator as gen  # noqa: E402

PATH = "@1/test/song.flac"
AI_CHORDS = [{"time": 0.0, "end": 2.0, "chord": "B"}, {"time": 2.0, "end": 4.0, "chord": "Bbm"}]
USER_CHORDS = [{"time": 0.0, "end": 2.44, "chord": "B"}, {"time": 2.44, "end": 4.0, "chord": "Bbm7"}]


class AccompanimentUserChordsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        root = Path(self.tmp.name)
        from chord_cache import song_hash
        self.h = song_hash(PATH)
        official = root / "chords" / f"{self.h}.json"
        official.parent.mkdir(parents=True)
        official.write_text(json.dumps({"chords": AI_CHORDS, "bpm": 100}), encoding="utf-8")
        self.user_file = root / "users" / "hitea" / "chords" / f"{self.h}.json"
        self.user_file.parent.mkdir(parents=True)
        self.user_file.write_text(json.dumps({"chords": USER_CHORDS}), encoding="utf-8")
        self.root = root
        self.seen = []

        def fake_generate(chords, **kw):
            self.seen.append([c["chord"] for c in chords])
            return {"left_hand": [], "right_hand": []}

        self.patches = [
            mock.patch.object(ai_api, "DATA_DIR", root),
            mock.patch.object(ai_api, "chord_file_for", lambda h: official),
            mock.patch.object(ai_api, "_accompaniment_melody", lambda h, path="": ([], {})),
            mock.patch.object(gen, "generate_accompaniment", fake_generate),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def call(self, version=None, simplify=0):
        return ai_api.get_accompaniment(path=PATH, style="Block", level="L1", section_type="default",
                                        instrument="piano", nocache=0, simplify=simplify, version=version)

    def cache_names(self):
        return sorted(p.name for p in (self.root / "accompaniments").glob("*.json"))

    def test_shown_user_version_is_what_gets_played(self):
        self.assertEqual(self.call("hitea")["chord_version"], "hitea")
        self.assertEqual(self.seen[-1], ["B", "Bbm7"])
        # No version (old callers, batch prewarm) keeps the AI chords.
        self.call(None)
        self.assertEqual(self.seen[-1], ["B", "Bbm"])

    def test_an_edit_regenerates_instead_of_hitting_the_old_cache(self):
        self.call("hitea")
        before = self.cache_names()
        edited = [dict(c) for c in USER_CHORDS]
        edited[1]["chord"] = "Eb"
        self.user_file.write_text(json.dumps({"chords": edited}), encoding="utf-8")
        self.call("hitea")
        self.assertEqual(self.seen[-1], ["B", "Eb"])
        self.assertEqual(len(self.cache_names()), len(before) + 1)

    def test_simplify_applies_to_the_user_chords_too(self):
        self.call("hitea", simplify=1)
        self.assertEqual(self.seen[-1], ["B", "Bbm"])

    def test_version_cannot_walk_out_of_the_users_dir(self):
        self.call("..")
        self.assertEqual(self.seen[-1], ["B", "Bbm"])


if __name__ == "__main__":
    unittest.main()
