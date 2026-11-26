"""Read the metronome mark (♩ = 69) off a sheet-music page.

homr / oemer don't emit tempo, so an OMR score fell back to 120 BPM. The mark
is plain printed text above the first system; rapidocr (already installed as a
homr dependency) reads it — the note glyph comes back as "J", "√", "d" or
nothing, but the "= 69" part is reliable.

Run as a subprocess by omr_processor (OCR is a CPU/ONNX workload, kept away
from the server's GIL):

    python omr_tempo.py <page.png>   → prints {"bpm": 69.0} or {"bpm": null}
"""

from __future__ import annotations

import json
import re
import sys
from typing import Iterable, Optional

TOP_FRACTION = 0.3          # the mark sits above the first system
BPM_MIN, BPM_MAX = 20, 300

_MARK_RE = re.compile(r"[=＝]\s*c?a?\.?\s*(\d{2,3})(?:\s*[-–]\s*\d{2,3})?\b")


def tempo_from_texts(texts: Iterable[str]) -> Optional[float]:
    """First "= NN" in reading order with NN a plausible BPM.

    Requiring the "=" keeps bar numbers, page numbers and fingering out; a
    range like "= 66-72" takes the first value.
    """
    for t in texts:
        m = _MARK_RE.search(t or "")
        if m:
            bpm = float(m.group(1))
            if BPM_MIN <= bpm <= BPM_MAX:
                return bpm
    return None


def detect_tempo(image_path: str) -> Optional[float]:
    import cv2
    from rapidocr import RapidOCR

    img = cv2.imread(image_path)
    if img is None:
        return None
    top = img[: max(1, int(img.shape[0] * TOP_FRACTION))]
    res = RapidOCR()(top)
    texts = list(res.txts or [])
    boxes = list(res.boxes) if res.boxes is not None else []
    if len(boxes) == len(texts):   # reading order: top to bottom, left to right
        order = sorted(range(len(texts)), key=lambda i: (round(boxes[i][0][1] / 20), boxes[i][0][0]))
        texts = [texts[i] for i in order]
    return tempo_from_texts(texts)


def main(argv=None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    try:
        bpm = detect_tempo(argv[0])
        out = {"bpm": bpm}
    except Exception as e:  # noqa: BLE001 — report, the caller falls back
        out = {"bpm": None, "error": f"{type(e).__name__}: {e}"}
    sys.stdout.write("\n" + json.dumps(out) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
