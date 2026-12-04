"""Background OCR for lead-sheet images (phrase import).

RapidOCR on one screenshot takes ~5 s on the PC (model load + detection),
longer on the NUC, so the request only enqueues (CLAUDE.md "long-running
operations"): a daemon thread runs omr_tempo.py in a SUBPROCESS (its own
interpreter / GIL, the same script the OMR import uses) and keeps the
result in memory; the client polls status every few seconds.

Job record: {status: queued|running|done|error, text, error, submitted_at}.
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Dict, Optional

from lead_sheet_import import lines_from_boxes

_SCRIPT = Path(__file__).resolve().parent / "omr_tempo.py"
_TIMEOUT_S = 180
_KEEP_S = 3600            # forget finished jobs after an hour

_jobs: Dict[str, Dict] = {}
_lock = threading.Lock()
_q: "queue.Queue[tuple]" = queue.Queue()
_worker: Optional[threading.Thread] = None


def _run(job: str, image_path: str) -> None:
    with _lock:
        _jobs[job]["status"] = "running"
    try:
        proc = subprocess.run([sys.executable, str(_SCRIPT), image_path], capture_output=True,
                              text=True, encoding="utf-8", errors="replace", timeout=_TIMEOUT_S)
        lines = [ln for ln in (proc.stdout or "").splitlines() if ln.strip().startswith("{")]
        if not lines:
            raise RuntimeError((proc.stderr or "no OCR output").strip()[-300:])
        out = json.loads(lines[-1])
        if out.get("error"):
            raise RuntimeError(out["error"])
        pages = out.get("pages") or []
        text = "\n\n".join(lines_from_boxes(p) for p in pages)
        with _lock:
            _jobs[job].update(status="done", text=text, completed_at=time.time())
    except Exception as exc:  # noqa: BLE001 — surfaced to the client
        with _lock:
            _jobs[job].update(status="error", error=str(exc)[:300], completed_at=time.time())
    finally:
        try:
            os.remove(image_path)
        except OSError:
            pass


def _loop() -> None:
    while True:
        job, path = _q.get()
        _run(job, path)


def enqueue(image_path: str) -> str:
    global _worker
    job = uuid.uuid4().hex[:12]
    now = time.time()
    with _lock:
        for k in [k for k, v in _jobs.items() if now - v.get("submitted_at", now) > _KEEP_S]:
            _jobs.pop(k, None)
        _jobs[job] = {"status": "queued", "submitted_at": now}
        if _worker is None or not _worker.is_alive():
            _worker = threading.Thread(target=_loop, name="sheet-ocr", daemon=True)
            _worker.start()
    _q.put((job, image_path))
    return job


def get_status(job: str) -> Optional[Dict]:
    with _lock:
        rec = _jobs.get(job)
        return dict(rec) if rec else None
