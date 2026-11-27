"""
Jam Tracks API — style-stratified representative song set for playing along.

Serves /api/jam_tracks/* endpoints backed by /data/jam_tracks.json and the
style-stratified groove dictionary at /data/models/groove.json.

Note: uses synchronous `def` (not `async def`) so FastAPI runs handlers in a
thread pool. File I/O in async handlers blocks the event loop.
"""

import json
import os
import threading
from pathlib import Path
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from personal_mode import require_personal_mode

router = APIRouter(prefix="/api", tags=["jam-tracks"])

DATA_DIR = Path(__file__).parent.parent / "data"
JAM_TRACKS_FILE = DATA_DIR / "jam_tracks.json"

# Library-wide styles (Christmas supplement + 器樂 buckets) built offline by
# build_jam_library_styles.py; merged in here. Missing file → base styles only.
LIBRARY_STYLES_FILE = DATA_DIR / "jam_library_styles.json"

# User edits on top of the two generated files above (which are rebuilt and
# would lose hand edits): {"added": {style: [track]}, "removed": {style: [path]},
# "hidden_styles": [style]}. Added tracks join a style (or create one); removed
# paths are hidden from that style whichever file they came from; a hidden
# style is dropped from the list. Audio files are never touched.
JAM_USER_FILE = DATA_DIR / "jam_user.json"
_user_lock = threading.Lock()

_cache: dict = {"mtime": 0, "data": None}
_lib_styles_cache: dict = {"mtime": 0, "data": {}}


def _load_jam_tracks() -> dict:
    """Load jam_tracks.json with mtime-aware caching."""
    if not JAM_TRACKS_FILE.is_file():
        raise HTTPException(
            status_code=503,
            detail="jam_tracks.json not built yet; run build_jam_tracks.py",
        )
    mtime = os.path.getmtime(JAM_TRACKS_FILE)
    if _cache["data"] is None or _cache["mtime"] != mtime:
        _cache["data"] = json.loads(JAM_TRACKS_FILE.read_text(encoding="utf-8"))
        _cache["mtime"] = mtime
    return _cache["data"]


def _load_library_styles() -> dict:
    """{style: [track, ...]} from jam_library_styles.json (mtime-cached)."""
    try:
        mtime = os.path.getmtime(LIBRARY_STYLES_FILE)
    except OSError:
        return {}
    if _lib_styles_cache["mtime"] != mtime:
        try:
            data = json.loads(LIBRARY_STYLES_FILE.read_text(encoding="utf-8"))
            styles = data.get("styles") if isinstance(data, dict) else None
            _lib_styles_cache["data"] = styles if isinstance(styles, dict) else {}
        except (OSError, ValueError):
            _lib_styles_cache["data"] = {}
        _lib_styles_cache["mtime"] = mtime
    return _lib_styles_cache["data"]


def _load_user() -> dict:
    try:
        data = json.loads(JAM_USER_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    added = data.get("added") if isinstance(data.get("added"), dict) else {}
    removed = data.get("removed") if isinstance(data.get("removed"), dict) else {}
    hidden = data.get("hidden_styles") if isinstance(data.get("hidden_styles"), list) else []
    return {"added": added, "removed": removed, "hidden_styles": hidden}


def _save_user(data: dict) -> None:
    tmp = JAM_USER_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, JAM_USER_FILE)


def _generated_style_tracks(style: str) -> list:
    """Curated sample first, then library-wide additions (deduped by path)."""
    base = [t for t in _load_jam_tracks().get("tracks", []) if t.get("style") == style]
    extra = _load_library_styles().get(style) or []
    seen = {t.get("path") for t in base}
    return base + [t for t in extra if t.get("path") not in seen]


def jam_style_tracks(style: Optional[str]) -> list:
    """Tracks for one Jam style: the curated jam_tracks.json sample first,
    then library-wide additions, then folders the user added — minus the
    songs the user removed from this style. No style → the curated sample."""
    if not style:
        return _load_jam_tracks().get("tracks", [])
    user = _load_user()
    if style in user["hidden_styles"]:
        return []
    tracks = _generated_style_tracks(style)
    seen = {t.get("path") for t in tracks}
    for t in user["added"].get(style) or []:
        if t.get("path") not in seen:
            tracks.append(t)
            seen.add(t.get("path"))
    hidden = set(user["removed"].get(style) or [])
    return [t for t in tracks if t.get("path") not in hidden] if hidden else tracks


@router.get("/jam_tracks/styles")
def jam_tracks_styles():
    """Return the list of available jam track styles with counts.

    Curated styles are sorted by size; library-only styles (器樂 …) follow
    in builder order so the instrument options stay grouped."""
    data = _load_jam_tracks()
    by_style = data.get("by_style", {})
    lib_styles = _load_library_styles()
    curated = [{"name": name, "count": len(jam_style_tracks(name))} for name in by_style]
    curated.sort(key=lambda s: -s["count"])
    library_only = [
        {"name": name, "count": len(jam_style_tracks(name))}
        for name, rows in lib_styles.items()
        if name not in by_style and rows
    ]
    known = set(by_style) | {s["name"] for s in library_only}
    user_only = [
        {"name": name, "count": len(jam_style_tracks(name))}
        for name in _load_user()["added"]
        if name not in known
    ]
    library_only = [s for s in library_only + user_only if s["count"]]
    hidden = set(_load_user()["hidden_styles"])
    if hidden:
        curated = [s for s in curated if s["name"] not in hidden]
        library_only = [s for s in library_only if s["name"] not in hidden]
    return {
        "total": data.get("total", 0),
        "target": data.get("target", 0),
        "generated_at": data.get("generated_at", ""),
        "styles": curated + library_only,
    }


@router.get("/jam_tracks")
def jam_tracks_list(
    style: Optional[str] = Query(default=None, description="Style filter (e.g. Jazz, POP/J-POP)"),
    limit: int = Query(default=50, ge=1, le=600),
    offset: int = Query(default=0, ge=0),
):
    """Paginated jam track list, optionally filtered by style."""
    tracks = jam_style_tracks(style)
    total = len(tracks)
    page = tracks[offset:offset + limit]
    return {
        "total": total,
        "limit": limit,
        "offset": offset,
        "style": style,
        "tracks": page,
    }


@router.get("/jam_tracks/groove")
def jam_tracks_groove(
    style: Optional[str] = Query(default=None, description="Style bucket for groove lookup"),
    context: str = Query(default="", description="Comma-separated degrees (e.g. I,vi,IV,V)"),
    top_k: int = Query(default=5, ge=1, le=20),
):
    """Style-aware groove pattern suggestion.

    With `style` set, queries the per-style sub-dictionary; otherwise falls
    back to the global groove dictionary. Context is a comma-separated list
    of chord degrees (Roman numerals as produced by pattern_extractor).
    """
    from ai.groove_dict import get_groove_dict

    gd = get_groove_dict()

    if style and style not in gd.available_styles():
        raise HTTPException(
            status_code=404,
            detail=f"Unknown style '{style}'. Available: {gd.available_styles()}",
        )

    ctx: List[str] = [c.strip() for c in context.split(",") if c.strip()] if context else []

    if ctx:
        patterns = gd.suggest_pattern(ctx, top_k=top_k, style=style)
        return {"style": style, "context": ctx, "patterns": patterns}
    else:
        return {
            "style": style,
            "patterns_4": gd.top_patterns(4, top_k, style=style),
            "patterns_8": gd.top_patterns(8, top_k, style=style),
        }


# ---------------------------------------------------------------------------
# User edits: add a library folder to a style / hide one song from a style.
# ---------------------------------------------------------------------------
class JamAddFolderIn(BaseModel):
    folder: str = Field(..., max_length=1024)
    style: str = Field(..., min_length=1, max_length=40)


class JamRemoveIn(BaseModel):
    style: str = Field(..., min_length=1, max_length=40)
    path: str = Field(..., min_length=1, max_length=1024)


_ADD_LIMIT = 5000


@router.post("/jam_tracks/add_folder", dependencies=[Depends(require_personal_mode)])
def jam_add_folder(body: JamAddFolderIn):
    """Add every audio file under a library folder to a Jam style (created if
    new). A song the user had removed from that style comes back."""
    from music_api import _tracks_for_source

    style = body.style.strip()
    if not style:
        raise HTTPException(status_code=400, detail="style is empty")
    _, tracks = _tracks_for_source("folder", body.folder.strip().strip("/"), "", "")
    tracks = [t for t in tracks if t.get("path")]
    if not tracks:
        raise HTTPException(status_code=404, detail="這個資料夾沒有可播放的歌曲")
    if len(tracks) > _ADD_LIMIT:
        raise HTTPException(status_code=400, detail=f"資料夾內歌曲太多（{len(tracks)} 首，上限 {_ADD_LIMIT}）")
    with _user_lock:
        user = _load_user()
        have = {t.get("path") for t in _generated_style_tracks(style)}
        rows = user["added"].setdefault(style, [])
        have |= {t.get("path") for t in rows}
        new = [
            {"path": t["path"], "title": t.get("title") or "", "artist": t.get("artist") or "",
             "style": style, "source": "user"}
            for t in tracks if t["path"] not in have
        ]
        rows.extend(new)
        if style in user["hidden_styles"]:  # adding to a deleted style brings it back
            user["hidden_styles"] = [h for h in user["hidden_styles"] if h != style]
        folder_paths = {t["path"] for t in tracks}
        restored = 0
        if user["removed"].get(style):
            before = len(user["removed"][style])
            user["removed"][style] = [p for p in user["removed"][style] if p not in folder_paths]
            restored = before - len(user["removed"][style])
        _save_user(user)
    return {"ok": True, "style": style, "added": len(new), "restored": restored,
            "already": len(tracks) - len(new) - restored, "count": len(jam_style_tracks(style))}


@router.post("/jam_tracks/remove", dependencies=[Depends(require_personal_mode)])
def jam_remove_track(body: JamRemoveIn):
    """Hide one song from a Jam style. The audio file is not touched."""
    style, path = body.style.strip(), body.path.strip()
    with _user_lock:
        user = _load_user()
        rows = user["added"].get(style) or []
        kept = [t for t in rows if t.get("path") != path]
        if len(kept) != len(rows):
            user["added"][style] = kept
            if not kept:
                del user["added"][style]
        if any(t.get("path") == path for t in _generated_style_tracks(style)):
            hidden = user["removed"].setdefault(style, [])
            if path not in hidden:
                hidden.append(path)
        _save_user(user)
    return {"ok": True, "style": style, "count": len(jam_style_tracks(style))}


class JamStyleIn(BaseModel):
    style: str = Field(..., min_length=1, max_length=40)


@router.post("/jam_tracks/delete_style", dependencies=[Depends(require_personal_mode)])
def jam_delete_style(body: JamStyleIn):
    """Delete a Jam style from the list. Songs the user added to it are
    dropped; a generated style (curated / library-wide) is remembered as
    hidden so the next rebuild does not bring it back. Audio is untouched."""
    style = body.style.strip()
    with _user_lock:
        user = _load_user()
        user["added"].pop(style, None)
        user["removed"].pop(style, None)
        if _generated_style_tracks(style) and style not in user["hidden_styles"]:
            user["hidden_styles"].append(style)
        _save_user(user)
    return {"ok": True, "style": style}
