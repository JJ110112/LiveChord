"""POST /api/ai/fingering — fingers for notes that carry none (the extracted
melody), so the sheet-music export can label the right hand in 旋 mode too."""
import sys
import unittest
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient


BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import ai_api  # noqa: E402


def _notes(pitches, step=0.25):
    return [{"time": i * step, "pitch": p} for i, p in enumerate(pitches)]


class TestFingeringApi(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        app.include_router(ai_api.router)
        self.client = TestClient(app)

    def post(self, notes, hand="right"):
        r = self.client.post("/api/ai/fingering", json={"notes": notes, "hand": hand})
        self.assertEqual(r.status_code, 200)
        return r.json()["fingers"]

    def test_scale_uses_thumb_under_not_five_finger_position(self):
        # An octave scale cannot be played in one 5-finger position; a usable
        # fingering must pass the thumb under (a 1 after a 3 or 4 going up).
        up = [60, 62, 64, 65, 67, 69, 71, 72]
        f = self.post(_notes(up))
        self.assertEqual(f[0], 1)
        self.assertTrue(any(f[i] == 1 and f[i - 1] in (3, 4) for i in range(1, len(f))), f)

    def test_one_finger_per_note_in_input_order(self):
        # The export maps fingers back by index; every note needs a 1-5 value.
        pitches = [67, 69, 71, 72, 74, 72, 71, 69, 67, 64, 62, 60]
        f = self.post(_notes(pitches))
        self.assertEqual(len(f), len(pitches))
        self.assertTrue(all(isinstance(x, int) and 1 <= x <= 5 for x in f), f)

    def test_repeated_pitch_with_step_does_not_reuse_finger_on_neighbour(self):
        # Two different adjacent pitches played by the same finger is unplayable
        # legato; the engine must change finger when the pitch changes by a step.
        f = self.post(_notes([64, 65, 64, 62, 60]))
        for i in range(1, len(f)):
            self.assertNotEqual(f[i], f[i - 1], f)

    def test_empty(self):
        self.assertEqual(self.post([]), [])


if __name__ == "__main__":
    unittest.main()
