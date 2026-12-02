"""Score → MP3 export. The point of the feature is that the two hands come out
balanced whatever the source velocities / density, so the tests pin the
balance math and the velocity scaling that feed the renderer."""
import sys
import unittest
from pathlib import Path
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient


BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import score_audio_api as sa  # noqa: E402


def _note_ons(midi: bytes):
    """(pitch, velocity) of every note-on in a single-track file."""
    data = midi[midi.index(b"MTrk") + 8:]
    out = []
    for i in range(len(data) - 2):
        if data[i] == 0x90:
            out.append((data[i + 1], data[i + 2]))
    return out


class TestBalance(unittest.TestCase):
    def test_hands_end_balance_db_apart_even_when_lh_renders_louder(self):
        # Dense LH chords measure louder than a single-note melody; after the
        # gains the RH must still sit exactly balance_db above the LH.
        lufs = {"rh": -24.0, "lh": -17.5}
        for bal in (-6.0, 0.0, 3.0, 9.0):
            g = sa.stem_gains(lufs, bal)
            rh_out = lufs["rh"] + g["rh"]
            lh_out = lufs["lh"] + g["lh"]
            self.assertAlmostEqual(rh_out - lh_out, bal, places=6)
            # Overall level is fixed, so the balance knob doesn't change loudness.
            self.assertAlmostEqual((rh_out + lh_out) / 2, sa.STEM_TARGET_LUFS, places=6)

    def test_silent_stem_is_dropped_and_lone_hand_normalized(self):
        g = sa.stem_gains({"rh": None, "lh": -30.0}, 3.0)
        self.assertEqual(set(g), {"lh"})
        self.assertAlmostEqual(-30.0 + g["lh"], sa.SOLO_TARGET_LUFS)

    def test_lufs_parser_reads_summary_value(self):
        stderr = "[Parsed_ebur128_0 @ x] t: 1 M: -20 S: -21 I: -22.0 LUFS\n  Integrated loudness:\n    I:         -23.4 LUFS\n"
        self.assertEqual(sa._LUFS_RE.findall(stderr)[-1], "-23.4")


class TestMidi(unittest.TestCase):
    def test_schema_v2_unit_velocities_are_scaled_to_midi_range(self):
        # Accompaniment events carry 0-1 velocities; writing them raw would
        # make every note velocity 1 (inaudible).
        notes = [sa.AudioNote(time=0, duration=0.5, pitch=60, velocity=0.72),
                 sa.AudioNote(time=0.5, duration=0.5, pitch=64, velocity=0.5)]
        self.assertEqual(_note_ons(sa.build_midi(notes, 0)), [(60, 91), (64, 64)])

    def test_midi_scale_velocities_kept_and_missing_defaults(self):
        notes = [sa.AudioNote(time=0, duration=0.5, pitch=60, velocity=100),
                 sa.AudioNote(time=0.5, duration=0.5, pitch=62)]
        self.assertEqual(_note_ons(sa.build_midi(notes, 0)), [(60, 100), (62, 80)])


class TestEndpoint(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        app.include_router(sa.router)
        app.dependency_overrides[sa.get_current_user] = lambda: "admin"
        self.client = TestClient(app)

    def test_missing_renderer_reports_which_tool(self):
        with mock.patch.object(sa, "find_ffmpeg", return_value=None), \
             mock.patch.object(sa, "find_fluidsynth", return_value="fs"), \
             mock.patch.object(sa, "find_soundfont", return_value="sf"):
            r = self.client.post("/api/export/score-audio", json={"rh": [{"time": 0, "pitch": 60}]})
        self.assertEqual(r.status_code, 503)
        self.assertIn("ffmpeg", r.json()["detail"])

    def test_empty_score_rejected_before_queueing(self):
        with mock.patch.object(sa, "find_ffmpeg", return_value="ff"), \
             mock.patch.object(sa, "find_fluidsynth", return_value="fs"), \
             mock.patch.object(sa, "find_soundfont", return_value="sf"):
            r = self.client.post("/api/export/score-audio", json={"rh": [], "lh": []})
        self.assertEqual(r.status_code, 400)

    def test_unknown_job_is_404(self):
        self.assertEqual(self.client.get("/api/export/score-audio/nope").status_code, 404)


if __name__ == "__main__":
    unittest.main()
