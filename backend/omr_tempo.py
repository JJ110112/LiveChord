"""Printed text on sheet-music pages: the metronome mark (♩ = 69) and the
text boxes sheet_chords.py turns into chord symbols (Am, F, B♭).

homr / oemer emit neither tempo nor chord symbols, so an OMR score fell back
to 120 BPM with chords guessed from the notes. Both are plain printed text;
rapidocr (already installed as a homr dependency) reads them — the note glyph
of a tempo mark comes back as "J", "√", "d" or nothing, but "= 69" is
reliable.

Run as a subprocess by omr_processor (OCR is a CPU/ONNX workload, kept away
from the server's GIL); one process for all pages so the model loads once:

    python omr_tempo.py <page1.png> [page2.png …]
      → {"bpm": 69.0 | null, "heights": [H, …],
         "pages": [[{"text", "x0", "y0", "x1", "y1"}, …], …]}

The tempo comes from the top 30 % of page 1.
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


def ocr_page(engine, image_path: str) -> tuple:
    """(height, [{"text", "x0", "y0", "x1", "y1"}]) in reading order."""
    import cv2

    img = cv2.imread(image_path)
    if img is None:
        return 0, []
    res = engine(img)
    texts = list(res.txts or [])
    boxes = list(res.boxes) if res.boxes is not None else []
    out = []
    for t, b in zip(texts, boxes):
        xs = [float(p[0]) for p in b]
        ys = [float(p[1]) for p in b]
        out.append({"text": str(t), "x0": min(xs), "y0": min(ys), "x1": max(xs), "y1": max(ys)})
    out.sort(key=lambda o: (round(o["y0"] / 20), o["x0"]))   # top to bottom, left to right
    return int(img.shape[0]), out


def tempo_from_page(height: int, boxes: list) -> Optional[float]:
    return tempo_from_texts(b["text"] for b in boxes if b["y1"] <= height * TOP_FRACTION)


def tempo_from_top_crop(engine, image_path: str) -> Optional[float]:
    """OCR of the top of page 1 on its own. On the full page OCR splits the
    note glyph and "=" off the mark and returns a bare "65", which can't be
    told from a bar number; the crop reads "= 65"."""
    import cv2

    img = cv2.imread(image_path)
    if img is None:
        return None
    res = engine(img[: max(1, int(img.shape[0] * TOP_FRACTION))])
    return tempo_from_texts(list(res.txts or []))


def read_pages(image_paths: list) -> dict:
    from rapidocr import RapidOCR

    engine = RapidOCR()
    heights, pages = [], []
    for p in image_paths:
        h, boxes = ocr_page(engine, p)
        heights.append(h)
        pages.append(boxes)
    bpm = None
    if pages:
        bpm = tempo_from_top_crop(engine, image_paths[0]) or tempo_from_page(heights[0], pages[0])
    return {"bpm": bpm, "heights": heights, "pages": pages}


def main(argv=None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    try:
        out = read_pages(list(argv))
    except Exception as e:  # noqa: BLE001 — report, the caller falls back
        out = {"bpm": None, "heights": [], "pages": [], "error": f"{type(e).__name__}: {e}"}
    sys.stdout.write("\n" + json.dumps(out, ensure_ascii=True) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
