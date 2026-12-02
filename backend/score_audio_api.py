"""Score → MP3 export (五線譜匯出 MP3).

The player sends the notes the sheet shows (RH + LH); the server renders each
hand to its own WAV stem with FluidSynth (piano SoundFont), measures each
stem's integrated loudness (EBU R128, ffmpeg ebur128), applies static gains so
the right hand sits `balance_db` above the left at a fixed overall level, mixes
through a peak limiter and encodes 320 kbps MP3.

Static per-stem gain (not per-note velocity tweaks) because the LH is denser —
chords + bass — so equal velocities do not sound equal; measuring the rendered
audio is what makes the balance hold for any song. Dynamics inside each hand
are untouched.

Rendering takes seconds to tens of seconds, so it follows the loose-coupling
pattern: POST validates + enqueues and returns a job id, one daemon worker
renders (the heavy work is in FluidSynth / ffmpeg subprocesses, which do not
hold the GIL), GET status is polled, GET file downloads. Files expire after
an hour.
"""
from __future__ import annotations

import glob
import logging
import os
import queue
import re
import shutil
import struct
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from auth_api import get_current_user
from midi_ingest import find_fluidsynth, find_soundfont

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/export", tags=["export"])

OUT_DIR = Path(__file__).resolve().parent.parent / "data" / "tmp_exports"
FILE_TTL_S = 3600
MAX_NOTES = 50000
MAX_SECONDS = 30 * 60
STEM_TARGET_LUFS = -19.0      # two stems at -19 sum to roughly -16 LUFS
SOLO_TARGET_LUFS = -16.0
LEAD_IN_S = 0.3               # silence kept before the first note
TAIL_S = 2.5                  # room for the last note's release + reverb


class AudioNote(BaseModel):
    time: float
    duration: float = 0.5
    pitch: int
    velocity: Optional[float] = None


class ScoreAudioRequest(BaseModel):
    rh: List[AudioNote] = Field(default_factory=list)
    lh: List[AudioNote] = Field(default_factory=list)
    balance_db: float = Field(3.0, ge=-12, le=12)   # RH loudness minus LH, dB
    title: str = ""


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------

def find_ffmpeg() -> Optional[str]:
    env = os.environ.get("LIVECHORD_FFMPEG")
    if env and os.path.isfile(env):
        return env
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    local = os.environ.get("LOCALAPPDATA", "")
    if local:
        hits = glob.glob(os.path.join(local, "Microsoft", "WinGet", "Packages", "*FFmpeg*", "*", "bin", "ffmpeg.exe"))
        if hits:
            return sorted(hits)[-1]
    return None


def _run(cmd: List[str], timeout: int = 300) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, timeout=timeout,
                          encoding="utf-8", errors="replace")


# ---------------------------------------------------------------------------
# MIDI (one track, one hand, 960 ticks per second)
# ---------------------------------------------------------------------------

TPQ = 480                      # tempo 120 → 960 ticks per second
TICKS_PER_S = TPQ * 2


def _vlq(n: int) -> bytes:
    out = [n & 0x7F]
    n >>= 7
    while n:
        out.append((n & 0x7F) | 0x80)
        n >>= 7
    return bytes(reversed(out))


def _velocity_scale(notes: List[AudioNote]) -> float:
    """Accompaniment velocities may be 0-1 (schema v2) or 0-127 (MIDI)."""
    vals = [n.velocity for n in notes if n.velocity is not None and n.velocity > 0]
    return 127.0 if vals and max(vals) <= 1.0 else 1.0


def build_midi(notes: List[AudioNote], offset: float) -> bytes:
    scale = _velocity_scale(notes)
    events = []  # (tick, order, bytes) — note-offs sort before note-ons at a tick
    for n in notes:
        if not (0 <= n.pitch <= 127):
            continue
        on = max(0, round((n.time - offset) * TICKS_PER_S))
        off = max(on + 1, round((n.time + max(0.05, n.duration) - offset) * TICKS_PER_S))
        vel = 80 if n.velocity is None or n.velocity <= 0 else round(n.velocity * scale)
        vel = max(1, min(127, vel))
        events.append((on, 1, bytes([0x90, n.pitch, vel])))
        events.append((off, 0, bytes([0x80, n.pitch, 0])))
    events.sort(key=lambda e: (e[0], e[1]))
    track = bytearray()
    track += b"\x00\xFF\x51\x03" + (500000).to_bytes(3, "big")   # 120 BPM
    track += b"\x00\xC0\x00"                                     # program 0: grand piano
    last = 0
    for tick, _, data in events:
        track += _vlq(tick - last) + data
        last = tick
    track += b"\x00\xFF\x2F\x00"
    header = b"MThd" + struct.pack(">IHHH", 6, 0, 1, TPQ)
    return header + b"MTrk" + struct.pack(">I", len(track)) + bytes(track)


# ---------------------------------------------------------------------------
# Render
# ---------------------------------------------------------------------------

_LUFS_RE = re.compile(r"I:\s*(-?[\d.]+|-inf)\s*LUFS")


def measure_lufs(ffmpeg: str, wav: Path) -> Optional[float]:
    proc = _run([ffmpeg, "-hide_banner", "-nostats", "-i", str(wav), "-af", "ebur128", "-f", "null", "-"])
    hits = _LUFS_RE.findall(proc.stderr or "")
    if not hits or hits[-1] == "-inf":
        return None
    v = float(hits[-1])
    return v if v > -70 else None


def stem_gains(lufs: Dict[str, Optional[float]], balance_db: float) -> Dict[str, float]:
    """dB gain per stem so RH − LH = balance_db at a fixed overall level.
    A silent / missing stem is left out; a lone stem goes to SOLO_TARGET."""
    live = {k: v for k, v in lufs.items() if v is not None}
    if len(live) == 1:
        k, v = next(iter(live.items()))
        return {k: SOLO_TARGET_LUFS - v}
    targets = {"rh": STEM_TARGET_LUFS + balance_db / 2, "lh": STEM_TARGET_LUFS - balance_db / 2}
    return {k: targets[k] - v for k, v in live.items()}


def render_mp3(req: ScoreAudioRequest, out_path: Path, work: Path) -> Dict:
    fluid, sf2, ffmpeg = find_fluidsynth(), find_soundfont(), find_ffmpeg()
    hands = {k: v for k, v in (("rh", req.rh), ("lh", req.lh)) if v}
    offset = max(0.0, min(n.time for ns in hands.values() for n in ns) - LEAD_IN_S)
    end = max(n.time + n.duration for ns in hands.values() for n in ns) - offset + TAIL_S

    stems: Dict[str, Path] = {}
    for k, ns in hands.items():
        mid = work / f"{k}.mid"
        mid.write_bytes(build_midi(ns, offset))
        wav = work / f"{k}.wav"
        proc = _run([fluid, "-ni", "-q", "-r", "44100", "-g", "0.5", "-T", "wav", "-F", str(wav), sf2, str(mid)])
        if proc.returncode != 0 or not wav.is_file():
            raise RuntimeError(f"fluidsynth failed ({k}): {(proc.stderr or '').strip()[-200:]}")
        stems[k] = wav

    lufs = {k: measure_lufs(ffmpeg, p) for k, p in stems.items()}
    gains = stem_gains(lufs, req.balance_db)
    if not gains:
        raise RuntimeError("rendered audio is silent")

    keys = list(gains)
    cmd = [ffmpeg, "-hide_banner", "-y"]
    for k in keys:
        cmd += ["-i", str(stems[k])]
    chains = [f"[{i}:a]volume={gains[k]:.2f}dB[s{i}]" for i, k in enumerate(keys)]
    mixed = "".join(f"[s{i}]" for i in range(len(keys)))
    mix = f"{mixed}amix=inputs={len(keys)}:normalize=0:duration=longest" if len(keys) > 1 else f"{mixed}anull"
    graph = ";".join(chains) + f";{mix},atrim=0:{end:.2f},alimiter=limit=0.89:level=false[out]"
    tmp = out_path.with_suffix(".tmp.mp3")
    cmd += ["-filter_complex", graph, "-map", "[out]", "-ar", "44100",
            "-c:a", "libmp3lame", "-b:a", "320k", "-metadata", f"title={req.title[:200]}", str(tmp)]
    proc = _run(cmd)
    if proc.returncode != 0 or not tmp.is_file():
        raise RuntimeError(f"ffmpeg mix failed: {(proc.stderr or '').strip()[-300:]}")
    os.replace(tmp, out_path)
    return {"lufs": lufs, "gain_db": {k: round(v, 2) for k, v in gains.items()}}


# ---------------------------------------------------------------------------
# Jobs
# ---------------------------------------------------------------------------

_jobs: Dict[str, Dict] = {}
_lock = threading.Lock()
_q: "queue.Queue[tuple]" = queue.Queue()
_worker: Optional[threading.Thread] = None


def _cleanup() -> None:
    now = time.time()
    with _lock:
        for jid in [j for j, r in _jobs.items() if now - r["created"] > FILE_TTL_S]:
            _jobs.pop(jid, None)
    if OUT_DIR.is_dir():
        for p in OUT_DIR.iterdir():
            try:
                if now - p.stat().st_mtime > FILE_TTL_S:
                    shutil.rmtree(p) if p.is_dir() else p.unlink()
            except OSError:
                pass


def _work_loop() -> None:
    while True:
        jid, req = _q.get()
        with _lock:
            _jobs[jid]["state"] = "running"
        work = OUT_DIR / f"{jid}_work"
        try:
            work.mkdir(parents=True, exist_ok=True)
            info = render_mp3(req, OUT_DIR / f"{jid}.mp3", work)
            with _lock:
                _jobs[jid].update(state="done", info=info)
        except Exception as e:  # report every failure to the poller
            logger.exception("[score-audio] job %s failed", jid)
            with _lock:
                _jobs[jid].update(state="error", error=str(e)[:400])
        finally:
            shutil.rmtree(work, ignore_errors=True)


def _ensure_worker() -> None:
    global _worker
    with _lock:
        if _worker is None or not _worker.is_alive():
            _worker = threading.Thread(target=_work_loop, name="score-audio", daemon=True)
            _worker.start()


@router.post("/score-audio")
def start_score_audio(body: ScoreAudioRequest, user: str = Depends(get_current_user)):
    missing = [n for n, ok in (("fluidsynth", find_fluidsynth()), ("soundfont", find_soundfont()),
                               ("ffmpeg", find_ffmpeg())) if not ok]
    if missing:
        raise HTTPException(503, detail=f"audio renderer unavailable: {', '.join(missing)} not found")
    count = len(body.rh) + len(body.lh)
    if count == 0:
        raise HTTPException(400, detail="no notes to render")
    if count > MAX_NOTES:
        raise HTTPException(400, detail=f"too many notes ({count} > {MAX_NOTES})")
    allnotes = body.rh + body.lh
    span = max(n.time + n.duration for n in allnotes) - min(n.time for n in allnotes)
    if span > MAX_SECONDS:
        raise HTTPException(400, detail=f"song too long to render ({span:.0f}s)")
    _cleanup()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    jid = uuid.uuid4().hex[:16]
    with _lock:
        _jobs[jid] = {"state": "queued", "created": time.time(), "title": body.title}
    _q.put((jid, body))
    _ensure_worker()
    return {"job_id": jid, "state": "queued"}


@router.get("/score-audio/{job_id}")
def score_audio_status(job_id: str, user: str = Depends(get_current_user)):
    with _lock:
        rec = _jobs.get(job_id)
        if not rec:
            raise HTTPException(404, detail="unknown or expired job")
        return {k: v for k, v in rec.items() if k in ("state", "error", "info")}


@router.get("/score-audio/{job_id}/file")
def score_audio_file(job_id: str, user: str = Depends(get_current_user)):
    with _lock:
        rec = _jobs.get(job_id)
    path = OUT_DIR / f"{job_id}.mp3"
    if not rec or rec.get("state") != "done" or not path.is_file():
        raise HTTPException(404, detail="file not ready or expired")
    name = re.sub(r'[<>:"/\\|?*]+', "_", rec.get("title") or "").strip() or "livechord_score"
    return FileResponse(path, media_type="audio/mpeg", filename=f"{name}.mp3")
