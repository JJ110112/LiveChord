"""Background worker for library tuning correction (scan + fix + revert).

Pattern mirrors beat_upgrade_queue: in-memory records, one daemon worker,
CPU-heavy steps (librosa analysis, soxr resample, beat tracking) inside a
lazily spawned ProcessPoolExecutor so the FastAPI threads keep their GIL.

Fix job for one library track:
  1. analyze (ai.tuning_detect.analyze_tuning) — must be ``fixable``
  2. skip when the song carries human data (user chord edits, human
     sections / feedback, chord_corrections rows) unless ``force``
  3. rewrite the source audio in place, original kept as ``<file>.bak``
     (the NAS file is shared by other players, so the source is fixed)
  4. move the chord JSON + every per-hash derived cache (melody, stems,
     accompaniment, ...) into data/tuning_pretune/<hash>/ — they were
     computed on the off-pitch audio. Revert moves them back.
  5. re-run BTC + beat tracking, write a fresh chord JSON stamped with
     ``tuning_correction``

song_hash is path-only, so ratings / recents / favourites keep working.

Scan job: analyze every library track under a path prefix, write
data/tuning_scan.json (rows sorted by |offset|). Batch fix enqueues one
fix job per fixable row.

The report is cumulative: rows of the previous report that this scan did not
(yet) reach are carried over, so an interrupted / cancelled scan never costs
the analyses already done. Folders in EXCLUDED_DIRS (no tonal content) are
never scanned or fixed. A scan can be cancelled between two tracks.
"""

from __future__ import annotations

import collections
import glob
import json
import logging
import os
import queue
import shutil
import sqlite3
import threading
import time
import uuid
from concurrent.futures import Future, ProcessPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

DATA_DIR = Path(__file__).parent.parent / "data"
PRETUNE_DIR = DATA_DIR / "tuning_pretune"
SCAN_REPORT = DATA_DIR / "tuning_scan.json"

# Per-hash derived data computed from the audio signal. Human data dirs
# (human_sections, human_feedback, melody_reviews) are NOT here.
_DERIVED_DIRS = (
    "accompaniments", "melodies", "melodies_v2", "melodies_rh_v2",
    "hybrid_melody", "hybrid_bass", "polyphonic_notes",
    "melody_candidates", "stems", "separated",
)

QUEUED, RUNNING, DONE, ERROR, SKIPPED = "queued", "running", "done", "error", "skipped"
CANCELLED = "cancelled"
# Library folders (any path component, case-insensitive) that are never scanned or fixed:
# nature / ambient recordings have no musical pitch.
EXCLUDED_DIRS = ("Ambient Sounds",)
_EXCLUDED_FOLDED = tuple(d.casefold() for d in EXCLUDED_DIRS)
# partial report is rewritten at most this often (the report holds every row, ~10 MB at 90k)
_PARTIAL_WRITE_EVERY_S = 60.0
_MAX_RECORDS = 500
# quarter-tone direction choices ("nearest" = smaller shift, decided per song)
DIRECTIONS = ("down", "up", "nearest")
# Scan keeps only this many analyses in flight, so a fix's own analyze/correct
# calls (same pool) are never stuck behind tens of thousands of queued scans.
_SCAN_WINDOW = 8


def is_excluded(path: str) -> bool:
    """True when any folder component of a library path is in EXCLUDED_DIRS."""
    parts = str(path).replace("\\", "/").split("/")[:-1]
    return any(p.strip().casefold() in _EXCLUDED_FOLDED for p in parts)


@dataclass
class _Record:
    id: str
    kind: str                      # "fix" | "scan"
    path: str = ""                 # library path (fix) or prefix (scan)
    force: bool = False
    direction: str = ""            # "down" | "up": admin's pick for quarter-tone songs
    autofix: bool = False          # scan jobs: fix each fixable row as soon as it is analyzed
    fixed: int = 0                 # autofix counters (scan jobs only)
    fix_skipped: int = 0
    fix_failed: int = 0
    skipped_done: int = 0          # scan: tracks with a .bak (already corrected) — not re-analyzed
    excluded: int = 0              # scan: tracks under EXCLUDED_DIRS, not scanned
    cancel_requested: bool = False # scan: stop after the track in progress
    reused: int = 0                # scan: rows reused from the previous report (file unchanged since)
    status: str = QUEUED
    step: str = ""
    progress: int = 0
    total: int = 0
    error: Optional[str] = None
    result: Optional[dict] = None
    submitted_at: float = field(default_factory=time.time)
    started_at: float = 0.0
    completed_at: float = 0.0


_jobs: dict[str, _Record] = {}
_queue: "queue.Queue[str]" = queue.Queue()
_lock = threading.Lock()
_worker_started = False
_pool: Optional[ProcessPoolExecutor] = None


def _get_pool() -> ProcessPoolExecutor:
    global _pool
    if _pool is None:
        _pool = ProcessPoolExecutor(max_workers=2)
    return _pool


# ---------------------------------------------------------------- subprocess

def _sub_analyze(full: str) -> dict:
    from ai.tuning_detect import analyze_tuning
    return analyze_tuning(full)


def _sub_correct(full: str, cents: float) -> dict:
    from ai.tuning_detect import correct_file, verify_corrected
    res = correct_file(full, cents)
    res["residual_cents"] = verify_corrected(full)
    return res


def _sub_beats(full: str, chords: list) -> dict:
    from beat_snap import analyze_and_snap_dynamic
    return analyze_and_snap_dynamic(full, chords)


# ---------------------------------------------------------------- helpers

def human_data_reasons(h: str) -> list[str]:
    """Why a song must not be auto-reprocessed (empty list = safe)."""
    reasons = []
    if (DATA_DIR / "human_sections" / f"{h}.json").is_file():
        reasons.append("human_sections")
    if glob.glob(str(DATA_DIR / "human_feedback" / f"{h}*")):
        reasons.append("human_feedback")
    users = DATA_DIR / "users"
    if users.is_dir():
        for u in users.iterdir():
            for sub, tag in (("chords", "user_chords"),
                             ("human_sections", "human_sections"),
                             ("human_feedback", "human_feedback")):
                if glob.glob(str(u / sub / f"{h}*")):
                    reasons.append(f"{tag}:{u.name}")
    db = DATA_DIR / "feedback.db"
    if db.is_file():
        try:
            with sqlite3.connect(str(db), timeout=10) as conn:
                n = conn.execute("SELECT COUNT(*) FROM chord_corrections WHERE song_hash=?",
                                 (h,)).fetchone()[0]
            if n:
                reasons.append(f"chord_corrections:{n}")
        except sqlite3.Error:
            pass
    return sorted(set(reasons))


def _derived_files(h: str) -> list[Path]:
    found = []
    for d in _DERIVED_DIRS:
        root = DATA_DIR / d
        if not root.is_dir():
            continue
        for pat in (f"{h}*", f"{h[:2]}/{h}*", f"*/{h}*"):
            found += [Path(p) for p in glob.glob(str(root / pat))]
    return sorted(set(found))


def _stash_derived(h: str) -> int:
    """Move chord JSON + derived caches into PRETUNE_DIR/<h>/ (revert restores)."""
    from chord_cache import chord_file_for
    dest = PRETUNE_DIR / h
    if dest.exists():
        shutil.rmtree(dest)  # leftover from an earlier fix that was reverted
    n = 0
    chords = chord_file_for(h)
    if chords.is_file():
        (dest / "chords").mkdir(parents=True, exist_ok=True)
        shutil.move(str(chords), str(dest / "chords" / chords.name))
        n += 1
    for f in _derived_files(h):
        rel = f.relative_to(DATA_DIR)
        (dest / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(f), str(dest / rel))
        n += 1
    return n


def _unstash_derived(h: str) -> int:
    from chord_cache import chord_file_for
    src = PRETUNE_DIR / h
    if not src.is_dir():
        return 0
    # the post-fix data was computed on corrected audio — drop it first
    cf = chord_file_for(h)
    if cf.is_file():
        cf.unlink()
    for f in _derived_files(h):
        shutil.rmtree(f) if f.is_dir() else f.unlink()
    n = 0
    for f in src.rglob("*"):
        if f.is_dir():
            continue
        rel = f.relative_to(src)
        target = cf if rel.parts[0] == "chords" else DATA_DIR / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(f), str(target))
        n += 1
    shutil.rmtree(src, ignore_errors=True)
    return n


# ---- human data time scaling -------------------------------------------------
# The fix resamples the audio (pitch AND speed), so the audio gets `factor` times
# longer. Human-made chord / section timestamps are positions in the OLD audio and
# have to be stretched by the same factor, or they drift (46 cents ~= 2.7%).

_TIME_KEYS = frozenset({"time", "start", "end", "duration", "t"})
_TIME_LISTS = frozenset({"beats", "downbeats"})


def _is_num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _scale_times(o, factor: float):
    """Return a copy of a chord / section JSON with every timestamp stretched."""
    if isinstance(o, dict):
        out = {}
        for k, v in o.items():
            if k in _TIME_KEYS and _is_num(v):
                out[k] = round(v * factor, 3)
            elif k in _TIME_LISTS and isinstance(v, list):
                out[k] = [round(x * factor, 3) if _is_num(x) else _scale_times(x, factor)
                          for x in v]
            elif k == "bpm" and _is_num(v):
                out[k] = round(v / factor, 1)       # longer audio -> slower tempo
            else:
                out[k] = _scale_times(v, factor)
        return out
    if isinstance(o, list):
        return [_scale_times(x, factor) for x in o]
    return o


def _human_time_files(h: str) -> list[Path]:
    """Human chord / section JSON that carries timestamps (see human_data_reasons)."""
    found = []
    g = DATA_DIR / "human_sections" / f"{h}.json"
    if g.is_file():
        found.append(g)
    users = DATA_DIR / "users"
    if users.is_dir():
        for u in users.iterdir():
            for sub in ("chords", "human_sections"):
                found += [Path(p) for p in glob.glob(str(u / sub / f"{h}*"))
                          if os.path.isfile(p) and p.endswith(".json")]
    return sorted(set(found))


def _scale_human_data(h: str, factor: float) -> dict:
    """Stretch human timestamps by ``factor``; originals are copied into
    PRETUNE_DIR/<h>/<same relative path> first, so revert restores them."""
    scaled, errors = [], []
    for f in _human_time_files(h):
        rel = f.relative_to(DATA_DIR)
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            backup = PRETUNE_DIR / h / rel
            backup.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(str(f), str(backup))
            tmp = str(f) + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(_scale_times(data, factor), fh, ensure_ascii=False, indent=2)
            os.replace(tmp, str(f))
            scaled.append(rel.as_posix())
        except Exception as e:
            logger.exception("tuning-fix %s: scaling %s failed", h, rel)
            errors.append(f"{rel.as_posix()}: {type(e).__name__}: {e}")
    # files with unknown timestamp layout are left alone — surface them instead
    unscaled = [os.path.basename(p) for p in glob.glob(str(DATA_DIR / "human_feedback" / f"{h}*"))]
    users = DATA_DIR / "users"
    if users.is_dir():
        for u in users.iterdir():
            unscaled += [f"{u.name}/{os.path.basename(p)}"
                         for p in glob.glob(str(u / "human_feedback" / f"{h}*"))]
    return {"factor": round(factor, 6), "scaled": scaled, "errors": errors, "unscaled": unscaled}


def _redetect(path: str, full: str, tuning_meta: dict) -> dict:
    """BTC + beat tracking, same fields as /api/chords/detect."""
    from chord_cache import chord_file_for, ensure_chord_bucket, song_hash, update_entry_from_file
    from chord_detect import detect_chords_and_key_isolated
    chords, key = detect_chords_and_key_isolated(full)
    try:
        beat_info = _get_pool().submit(_sub_beats, full, chords).result()
    except Exception as e:
        logger.warning("tuning-fix %s: beat tracking failed: %s", path, e)
        beat_info = {}
    sheet = {"path": path, "key": key, "capo": 0, "source": "btc", "chords": chords,
             "tuning_correction": tuning_meta}
    if beat_info.get("bpm"):
        sheet["bpm"] = round(float(beat_info["bpm"]), 1)
    if beat_info.get("beats_source"):
        for k in ("beats", "downbeats", "tempo_curve"):
            sheet[k] = beat_info.get(k, [])
        sheet["beats_source"] = beat_info["beats_source"]
        sheet["beat_version"] = beat_info.get("beat_version", 0)
    h = song_hash(path)
    ensure_chord_bucket(h)
    cf = chord_file_for(h)
    tmp = str(cf) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(sheet, f, ensure_ascii=False, indent=2)
    os.replace(tmp, str(cf))
    update_entry_from_file(path)
    return {"key": key, "chord_count": len(chords), "bpm": sheet.get("bpm")}


# ---------------------------------------------------------------- jobs

def _run_fix(rec: _Record):
    from chord_cache import song_hash
    from config import resolve_path
    if is_excluded(rec.path):
        rec.status, rec.result = SKIPPED, {"reason": "excluded_folder"}
        return
    full = resolve_path(rec.path)
    h = song_hash(rec.path)
    if not os.path.isfile(full):
        raise FileNotFoundError(f"audio not found: {full}")
    if os.path.exists(full + ".bak"):
        rec.status, rec.result = SKIPPED, {"reason": "already_corrected"}
        return
    rec.step = "analyzing"
    a = _get_pool().submit(_sub_analyze, full).result()
    from ai.tuning_detect import WRITABLE_EXTS, forced_correction_cents
    cents = a["offset_cents"]
    forced = (not a["fixable"] and a["reason"] == "ambiguous_quarter_tone"
              and rec.direction in DIRECTIONS
              and os.path.splitext(full)[1].lower() in WRITABLE_EXTS)
    if forced:
        cents = forced_correction_cents(a["offset_cents"], rec.direction)
    elif not a["fixable"]:
        rec.status, rec.result = SKIPPED, {"reason": a["reason"], "analysis": a}
        return
    human = human_data_reasons(h)
    if human and not rec.force:
        rec.status, rec.result = SKIPPED, {"reason": "human_data", "human": human, "analysis": a}
        return
    rec.step = "correcting"
    c = _get_pool().submit(_sub_correct, full, cents).result()
    rec.step = "stashing"
    stashed = _stash_derived(h)
    meta = {"applied": True, "cents": cents, "spread": a["spread_cents"],
            "measured_cents": a["offset_cents"], "forced_direction": rec.direction if forced else None,
            "residual_cents": c.get("residual_cents"), "method": "resample_pitch_and_speed",
            "factor": round(c["factor"], 6), "backup": os.path.basename(c["backup"]),
            "duration_before": c["duration_before"], "duration_after": c["duration_after"],
            "human_data_overridden": human, "at": int(time.time())}
    human_scaled = None
    if human:
        rec.step = "scaling human data"
        human_scaled = _scale_human_data(h, c["factor"])
        meta["human_time_scaled"] = human_scaled["scaled"]
    rec.step = "redetecting"
    det = _redetect(rec.path, full, meta)
    rec.result = {"analysis": a, "correction": meta, "stashed_files": stashed, "chords": det}
    if human_scaled is not None:
        rec.result["human_scaling"] = human_scaled
    logger.info("tuning-fix %s: %+.1f cents, residual %s, %d caches stashed",
                rec.path, cents, c.get("residual_cents"), stashed)


def _failed_future(exc: BaseException) -> Future:
    f: Future = Future()
    f.set_exception(exc)
    return f


def _autofix_row(rec: _Record, row: dict):
    """Fix one just-analyzed scan row inline (scan worker thread), update counters."""
    child = _Record(id=f"{rec.id}-fix", kind="fix", path=row["path"], force=rec.force,
                    direction=rec.direction)
    rec.step = f"修正 {row['path']}"
    try:
        _run_fix(child)
        if child.status == SKIPPED:
            rec.fix_skipped += 1
            row["fix"] = "skipped:" + str((child.result or {}).get("reason", ""))
        else:
            rec.fixed += 1
            row["corrected"] = True
            row["fix"] = "done"
    except Exception as e:
        logger.exception("tuning scan+fix %s failed", row["path"])
        rec.fix_failed += 1
        row["fix"] = f"error: {type(e).__name__}: {e}"
    finally:
        rec.step = ""


def _autofix_wanted(rec: _Record, row: dict) -> bool:
    if not rec.autofix or row.get("corrected"):
        return False
    return bool(row.get("fixable")
                or (rec.direction in DIRECTIONS
                    and row.get("reason") == "ambiguous_quarter_tone"))


_ROW_META = ("path", "title", "artist", "corrected", "fix", "cached", "excluded")


def _load_prev_report() -> tuple[list, float]:
    """Rows of the last report (every row, kept in the next report) + its write time."""
    try:
        rep = read_report()
    except Exception:
        return [], 0.0
    if not rep:
        return [], 0.0
    return [r for r in rep.get("rows", []) if r.get("path")], float(rep.get("at") or 0)


def _reusable(old: dict) -> bool:
    """May this old row stand in for a fresh analysis?

    Errors and rows without a measurement: never. Rows measured before the
    stable-pitch gate (no analysis_version) are reused only when they cannot lead
    to a fix — a fixable / quarter-tone row must be re-measured with the gate.
    """
    from ai.tuning_detect import ANALYSIS_VERSION
    if old.get("offset_cents") is None or str(old.get("reason", "")).startswith("error"):
        return False
    if old.get("analysis_version") == ANALYSIS_VERSION:
        return True
    return not (old.get("fixable") or old.get("reason") == "ambiguous_quarter_tone")


def _done_future(value: dict) -> Future:
    f: Future = Future()
    f.set_result(value)
    return f


def _run_scan(rec: _Record):
    from config import resolve_path
    from data_cache import get_library_tracks
    tracks, excluded = [], 0
    for t in get_library_tracks():
        path = str(t.get("path", ""))
        if not path.startswith(rec.path):
            continue
        if is_excluded(path):
            excluded += 1
            continue
        tracks.append(t)
    rec.excluded = excluded
    rec.total = len(tracks)
    rows = []
    pool = _get_pool()
    pending: collections.deque = collections.deque()
    it = iter(tracks)
    prev_all, prev_at = _load_prev_report()
    prev_rows = {r["path"]: r for r in prev_all}
    _backup_report_once()
    last_write = time.time()

    def _fill():
        while len(pending) < _SCAN_WINDOW and not rec.cancel_requested:
            t = next(it, None)
            if t is None:
                return
            kind = "run"
            try:
                full = resolve_path(t["path"])
                if os.path.exists(full + ".bak"):
                    # already corrected: nothing to measure, skip the expensive analysis
                    old = prev_rows.get(t["path"], {})
                    fut = _done_future({**{k: v for k, v in old.items() if k not in _ROW_META},
                                        "fixable": False, "reason": "already_corrected"})
                    kind = "corrected"
                else:
                    old = prev_rows.get(t["path"])
                    try:
                        # each row remembers when it was measured (a carried-over row keeps
                        # its own time); rows from older reports fall back to the report time
                        measured_at = float((old or {}).get("analyzed_at") or prev_at)
                        unchanged = (old is not None and _reusable(old)
                                     and os.stat(full).st_mtime <= measured_at)
                    except OSError:
                        unchanged = False   # can't stat -> just analyze it again
                    if unchanged:
                        fut = _done_future({k: v for k, v in old.items() if k not in _ROW_META})
                        kind = "reused"
                    else:
                        fut = pool.submit(_sub_analyze, full)
            except Exception as e:
                full, fut, kind = "", _failed_future(e), "run"
            pending.append((t, full, fut, kind))

    _fill()
    while pending:
        t, full, fut, kind = pending.popleft()
        _fill()
        if kind == "corrected":
            rec.skipped_done += 1
        elif kind == "reused":
            rec.reused += 1
        row = {"path": t["path"], "title": t.get("title", ""), "artist": t.get("artist", ""),
               "corrected": kind == "corrected"}
        try:
            row.update(fut.result())
        except Exception as e:
            row.update({"fixable": False, "reason": f"error: {type(e).__name__}: {e}"})
        if kind == "run" and not str(row.get("reason", "")).startswith("error"):
            row["analyzed_at"] = int(time.time())
        elif kind == "reused":
            row.setdefault("analyzed_at", int(prev_at))
        if _autofix_wanted(rec, row):
            _autofix_row(rec, row)
        rows.append(row)
        rec.progress += 1
        if time.time() - last_write >= _PARTIAL_WRITE_EVERY_S:
            _write_report(rec, rows, prev_all, partial=True)
            last_write = time.time()
        if rec.cancel_requested:
            break   # the track in progress (and its fix) is finished; nothing new is started
    for _, _, fut, _ in pending:
        fut.cancel()    # only matters after a cancel: drop analyses that have not started
    cancelled = rec.cancel_requested and rec.progress < rec.total
    _write_report(rec, rows, prev_all, partial=cancelled, cancelled=cancelled)
    rec.result = {"total": len(rows), "fixable": sum(1 for r in rows if r.get("fixable")),
                  "report": str(SCAN_REPORT), "skipped_done": rec.skipped_done,
                  "reused": rec.reused, "excluded": rec.excluded,
                  "no_stable_pitch": sum(1 for r in rows if r.get("reason") == "no_stable_pitch"),
                  "cancelled": cancelled}
    if rec.autofix:
        rec.result.update({"fixed": rec.fixed, "fix_skipped": rec.fix_skipped,
                           "fix_failed": rec.fix_failed})
    if cancelled:
        rec.status = CANCELLED


def _backup_report_once():
    """Keep the report the previous code version wrote: copy it aside, never overwrite."""
    bak = SCAN_REPORT.with_name(SCAN_REPORT.stem + ".before-v2.json")
    try:
        if SCAN_REPORT.is_file() and not bak.exists():
            shutil.copy2(str(SCAN_REPORT), str(bak))
    except OSError:
        logger.warning("tuning scan: could not back up the previous report", exc_info=True)


def _carry_rows(rows: list, prev_all: list) -> list:
    """Previous-report rows this scan has not (re)written. Rows under an excluded
    folder stay for reference but can no longer be fixed."""
    seen = {r["path"] for r in rows}
    out = []
    for r in prev_all:
        if r["path"] in seen:
            continue
        if is_excluded(r["path"]):
            r = {**r, "excluded": True, "fixable": False}
        out.append(r)
    return out


def _write_report(rec: _Record, rows: list, prev_all: list, partial: bool,
                  cancelled: bool = False):
    carried = _carry_rows(rows, prev_all)
    merged = sorted(rows + carried, key=lambda r: -abs(r.get("offset_cents") or 0))
    data = {"prefix": rec.path, "partial": partial, "cancelled": cancelled,
            "scanned": len(rows), "carried": len(carried), "excluded": rec.excluded,
            "total": rec.total, "at": int(time.time()), "rows": merged}
    tmp = str(SCAN_REPORT) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, str(SCAN_REPORT))


def read_report() -> Optional[dict]:
    if not SCAN_REPORT.is_file():
        return None
    return json.loads(SCAN_REPORT.read_text(encoding="utf-8"))


def revert(path: str) -> dict:
    """Restore the original audio and the pre-fix chord JSON / caches (fast)."""
    from ai.tuning_detect import revert_file
    from chord_cache import song_hash, update_entry_from_file
    from config import resolve_path
    full = resolve_path(path)
    revert_file(full)
    n = _unstash_derived(song_hash(path))
    try:
        update_entry_from_file(path)
    except Exception:
        pass
    return {"ok": True, "path": path, "restored_files": n}


# ---------------------------------------------------------------- queue API

def _evict():
    if len(_jobs) <= _MAX_RECORDS:
        return
    old = sorted((r for r in _jobs.values() if r.status not in (QUEUED, RUNNING)),
                 key=lambda r: r.completed_at or r.submitted_at)
    for r in old[:len(_jobs) - _MAX_RECORDS]:
        _jobs.pop(r.id, None)


def enqueue(kind: str, path: str, force: bool = False, direction: str = "",
            autofix: bool = False) -> dict:
    with _lock:
        for r in _jobs.values():
            if r.kind == kind and r.path == path and r.status in (QUEUED, RUNNING):
                return {"id": r.id, "status": "duplicate"}
        rec = _Record(id=uuid.uuid4().hex[:10], kind=kind, path=path, force=force,
                      direction=direction or "", autofix=autofix)
        _jobs[rec.id] = rec
        _evict()
    _queue.put(rec.id)
    _ensure_worker()
    return {"id": rec.id, "status": QUEUED}


def cancel_scans(job_id: Optional[str] = None) -> dict:
    """Cancel scan jobs (all of them, or one by id). A queued scan is cancelled at once;
    a running one stops after the track it is on — its fix is never interrupted
    mid-write — and writes the report with everything measured so far."""
    cancelled, stopping = [], []
    with _lock:
        for r in _jobs.values():
            if r.kind != "scan" or (job_id and r.id != job_id):
                continue
            if r.status == QUEUED:
                r.status, r.completed_at = CANCELLED, time.time()
                cancelled.append(r.id)
            elif r.status == RUNNING and not r.cancel_requested:
                r.cancel_requested = True
                stopping.append(r.id)
    return {"cancelled": cancelled, "stopping": stopping}


def get_status(job_id: Optional[str] = None) -> dict:
    with _lock:
        if job_id:
            r = _jobs.get(job_id)
            return asdict(r) if r else {}
        recs = sorted(_jobs.values(), key=lambda r: -r.submitted_at)
        return {"jobs": [asdict(r) for r in recs[:100]],
                "pending": sum(1 for r in recs if r.status in (QUEUED, RUNNING))}


def _worker():
    while True:
        jid = _queue.get()
        rec = _jobs.get(jid)
        if rec is None or rec.status != QUEUED:
            continue    # evicted, or cancelled while it was waiting
        rec.status, rec.started_at = RUNNING, time.time()
        try:
            (_run_scan if rec.kind == "scan" else _run_fix)(rec)
            if rec.status == RUNNING:
                rec.status = DONE
        except Exception as e:
            logger.exception("tuning job %s (%s %s) failed", jid, rec.kind, rec.path)
            rec.status, rec.error = ERROR, f"{type(e).__name__}: {e}"
        rec.step = ""
        rec.completed_at = time.time()


def _ensure_worker():
    global _worker_started
    with _lock:
        if _worker_started:
            return
        threading.Thread(target=_worker, name="tuning-fix", daemon=True).start()
        _worker_started = True
