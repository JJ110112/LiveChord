"""音樂庫 API — 瀏覽、搜尋、串流、metadata"""

import os
import re
import json
import time
import hashlib
import random
import threading
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Query
from fastapi.responses import FileResponse, StreamingResponse, Response

from mutagen import File as MutagenFile
from mutagen.flac import FLAC

from config import get_music_root, get_music_roots, set_music_roots, resolve_path, is_beta_mode, is_personal_mode
from batch_state import BatchState
from task_lock import get_task_lock

router = APIRouter(prefix="/api", tags=["music"])
DATA_DIR = Path(__file__).parent.parent / "data"
CACHE_FILE = DATA_DIR / "library_cache.json"

# Supported audio formats — keep in sync with backend/process_api.py ALLOWED_MIME_TYPES.
# m4a deliberately excluded: Modal libsndfile cannot decode it (LiveChord-735, commit e102564).
SUPPORTED_AUDIO_EXTS = (".flac", ".mp3", ".wav", ".ogg")
AUDIO_MIME = {
    ".flac": "audio/flac",
    ".mp3":  "audio/mpeg",
    ".wav":  "audio/wav",
    ".ogg":  "audio/ogg",
}


def _is_supported_audio(name: str) -> bool:
    return name.lower().endswith(SUPPORTED_AUDIO_EXTS)

# ---------------------------------------------------------------------------
# 掃描狀態（背景執行緒共享）
# ---------------------------------------------------------------------------
_scan_state = BatchState(
    progress=0, total_dirs=0,
    new_tracks=0, updated_tracks=0, deleted_tracks=0,
    mode="", error="",
)

# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _safe_path(path: str) -> str:
    """驗證路徑在任一 MUSIC_ROOT 內，防止路徑穿越"""
    resolved = os.path.realpath(path)
    c_clean_resolved = resolved.rstrip("/\\").lower()
    
    for root in get_music_roots():
        root_real = os.path.realpath(root)
        c_clean_root = root_real.rstrip("/\\").lower()
        
        # 1. 寬鬆比對 (prefix match)
        if c_clean_resolved.startswith(c_clean_root + os.sep) or c_clean_resolved == c_clean_root:
            return resolved
            
        # 2. 嚴格比對 (commonpath) 作為 fallback
        try:
            common = os.path.commonpath([resolved, root_real])
            if common.rstrip("/\\").lower() == c_clean_root:
                return resolved
        except ValueError:
            pass
            
    # 若失敗，印出詳細日誌以供除錯
    print(f"[DEBUG] _safe_path REJECTED: path='{path}'")
    print(f"        resolved: '{resolved}'")
    print(f"        roots: {get_music_roots()}")
    raise HTTPException(status_code=403, detail="路徑不允許 (SafePath check failed)")


def _read_audio_meta(filepath: str) -> dict:
    """讀取音訊 metadata（FLAC/MP3/WAV/OGG 通用，靠 mutagen 自動分派）"""
    fallback_title = os.path.splitext(os.path.basename(filepath))[0]
    try:
        audio = MutagenFile(filepath, easy=True)
        if audio is None or audio.info is None:
            raise ValueError("unrecognized format")
        return {
            "title":  (audio.get("title")  or [fallback_title])[0],
            "artist": (audio.get("artist") or [""])[0],
            "album":  (audio.get("album")  or [""])[0],
            "genre":  (audio.get("genre")  or [""])[0],
            "duration":        round(audio.info.length, 2),
            "sample_rate":     getattr(audio.info, "sample_rate", 0) or 0,
            "bits_per_sample": getattr(audio.info, "bits_per_sample", 0) or 0,
            "channels":        getattr(audio.info, "channels", 0) or 0,
        }
    except Exception:
        return {
            "title": fallback_title, "artist": "", "album": "",
            "genre": "", "duration": 0, "sample_rate": 0,
            "bits_per_sample": 0, "channels": 0,
        }


def _find_cover(filepath: str) -> Optional[str]:
    """尋找同目錄的 cover.jpg"""
    directory = os.path.dirname(filepath)
    for name in ("cover.jpg", "cover.png", "Cover.jpg", "folder.jpg"):
        cover = os.path.join(directory, name)
        if os.path.isfile(cover):
            return cover
    return None


def _find_cover_in_tree(folder_path: str) -> Optional[str]:
    """對資料夾套用 fallback：先找同層封面，沒有就遞迴找第一個子目錄的封面。"""
    if not os.path.isdir(folder_path):
        return None

    for name in ("cover.jpg", "cover.png", "Cover.jpg", "folder.jpg"):
        cover = os.path.join(folder_path, name)
        if os.path.isfile(cover):
            return cover

    # 若此資料夾沒有封面，嘗試第一個有封面的子目錄；避免長路徑資料夾卡片空白。
    try:
        children = sorted(os.listdir(folder_path), key=lambda s: s.lower())
    except OSError:
        return None

    for child in children:
        full = os.path.join(folder_path, child)
        if not os.path.isdir(full):
            continue
        cover = _find_cover_in_tree(full)
        if cover:
            return cover
    return None


def _directory_has_cover(folder_path: str) -> bool:
    """Return True if the folder or any nested child folder contains a cover file."""
    return bool(_find_cover_in_tree(folder_path))


def _extract_embedded_cover(filepath: str):
    """回傳 (data, mime) 或 None — 支援 flac / mp3 (ID3 APIC) / ogg (METADATA_BLOCK_PICTURE)"""
    ext = os.path.splitext(filepath)[1].lower()
    try:
        if ext == ".flac":
            audio = FLAC(filepath)
            if audio.pictures:
                pic = audio.pictures[0]
                return pic.data, pic.mime or "image/jpeg"
        elif ext == ".mp3":
            from mutagen.id3 import ID3, ID3NoHeaderError
            try:
                tags = ID3(filepath)
            except ID3NoHeaderError:
                return None
            apics = tags.getall("APIC")
            if apics:
                pic = apics[0]
                return pic.data, pic.mime or "image/jpeg"
        elif ext == ".ogg":
            from mutagen.oggvorbis import OggVorbis
            from mutagen.flac import Picture
            import base64
            audio = OggVorbis(filepath)
            b64s = audio.get("metadata_block_picture", [])
            if b64s:
                pic = Picture(base64.b64decode(b64s[0]))
                return pic.data, pic.mime or "image/jpeg"
        # wav 內嵌封面極少見，先不支援
    except Exception:
        pass
    return None


def _has_cover(filepath: str) -> bool:
    """檢查是否有封面（同目錄檔案或內嵌）"""
    if _find_cover(filepath):
        return True
    return _extract_embedded_cover(filepath) is not None


from chord_cache import get_chord_summary as _get_chord_summary, song_hash, chord_file_for

# ---------------------------------------------------------------------------
# browse
# ---------------------------------------------------------------------------

def _check_browse_access(authorization: str = Header(None)):
    """Only personal-mode (LAN) callers can browse the NAS file tree.
    In beta or public, NAS path exposure is forbidden — admin must come via token."""
    if is_personal_mode():
        return
    if not authorization:
        raise HTTPException(status_code=403, detail="Browse not available")
    token = authorization.replace("Bearer ", "")
    import sqlite3
    db = Path(__file__).parent.parent / "data" / "users.db"
    with sqlite3.connect(db, timeout=10) as conn:
        row = conn.execute("SELECT is_admin FROM users WHERE token=?", (token,)).fetchone()
        if not row or row[0] != 1:
            raise HTTPException(status_code=403, detail="Browse not available")


@router.get("/browse")
def browse(path: str = Query(default=""), _=Depends(_check_browse_access)):
    """瀏覽目錄（支援多音樂庫）"""
    roots = get_music_roots()

    # 空路徑且有多根目錄：顯示虛擬根列表
    if not path and len(roots) > 1:
        entries = []
        for i, r in enumerate(roots):
            # 磁碟機根目錄 (Y:\) → 取碟符 "Y:"，一般目錄 → 取資料夾名
            drive, _ = os.path.splitdrive(r)
            label = drive if drive else (os.path.basename(r.rstrip("\\/")) or r)
            vpath = f"@{i}"
            has_cover = _directory_has_cover(r)
            entries.append({
                "name": label, "path": vpath, "is_dir": True,
                "has_cover": has_cover,
            })
        return {"current": "", "entries": entries}

    # 決定實際根目錄與相對路徑前綴
    root_idx = 0
    browse_rel = path
    if path.startswith("@"):
        # @N 或 @N/sub/path
        parts = path.split("/", 1)
        try:
            root_idx = int(parts[0][1:])
        except ValueError:
            root_idx = 0
        browse_rel = parts[1] if len(parts) > 1 else ""
    rel_prefix = f"@{root_idx}/" if root_idx > 0 else ""

    if root_idx >= len(roots):
        raise HTTPException(status_code=404, detail="音樂庫索引不存在")

    root = roots[root_idx]
    target = os.path.join(root, browse_rel) if browse_rel else root
    target = _safe_path(target)

    if not os.path.isdir(target):
        raise HTTPException(status_code=404, detail="目錄不存在")

    entries = []
    try:
        items = sorted(os.listdir(target))
    except PermissionError:
        raise HTTPException(status_code=403, detail="無法存取目錄")

    for name in items:
        full = os.path.join(target, name)
        if name.startswith(".") or name.startswith("_") or name in (
                "#recycle", "@eaDir", "@tmp", "#snapshot"):
            continue
        inner_rel = os.path.relpath(full, root).replace("\\", "/")
        rel = rel_prefix + inner_rel
        if os.path.isdir(full):
            cover = _directory_has_cover(full)
            entries.append({
                "name": name, "path": rel, "is_dir": True,
                "has_cover": cover,
            })
        elif _is_supported_audio(name):
            summary = _get_chord_summary(rel)
            entries.append({
                "name": name, "path": rel, "is_dir": False,
                "has_cover": True,
                **summary,
            })
    current_rel = os.path.relpath(target, root).replace("\\", "/")
    if current_rel == ".":
        # 根目錄層級
        if len(roots) > 1:
            drive, _ = os.path.splitdrive(root)
            current_display = f"@{root_idx}"
        else:
            current_display = ""
    else:
        current_display = rel_prefix + current_rel
    return {"current": current_display, "entries": entries}


# ---------------------------------------------------------------------------
# playlist queue
# ---------------------------------------------------------------------------

def _split_root_rel(rel_path: str) -> tuple[int, str]:
    p = (rel_path or "").replace("\\", "/").strip("/")
    if p.startswith("@"):
        parts = p.split("/", 1)
        try:
            root_idx = int(parts[0][1:])
        except ValueError:
            root_idx = 0
        return root_idx, (parts[1].strip("/") if len(parts) > 1 else "")
    return 0, p


def _path_in_folder(track_path: str, folder_path: str) -> bool:
    track_root, track_rel = _split_root_rel(track_path)
    folder_root, folder_rel = _split_root_rel(folder_path)
    if track_root != folder_root:
        return False
    if not folder_rel:
        return True
    folder_rel = folder_rel.rstrip("/")
    return track_rel == folder_rel or track_rel.startswith(folder_rel + "/")


def _queue_track(t: dict) -> dict:
    path = (t.get("path") or "").replace("\\", "/")
    name = t.get("name") or os.path.basename(path)
    return {
        "path": path,
        "name": name,
        "title": t.get("title") or os.path.splitext(name)[0],
        "artist": t.get("artist") or "",
        "album": t.get("album") or "",
        "duration": t.get("duration") or 0,
    }


def _sort_queue_tracks(tracks: list[dict]) -> list[dict]:
    return sorted(
        tracks,
        key=lambda t: (
            (t.get("path") or "").lower(),
            (t.get("title") or "").lower(),
        ),
    )


def _shuffle_queue_tracks(tracks: list[dict], seed: str) -> list[dict]:
    digest = hashlib.sha256((seed or "livechord").encode("utf-8")).hexdigest()
    rng = random.Random(int(digest[:16], 16))
    shuffled = list(tracks)
    rng.shuffle(shuffled)
    return shuffled


# ---------------------------------------------------------------------------
# Circle-of-fifths queue ("circle" mode)
# ---------------------------------------------------------------------------
# Groups tracks by key signature and walks the circle of fifths
# (C → G → D → A → …) so consecutive songs share most of their notes.
# A minor key joins its relative major (Am → C, Em → G): BTC often confuses
# the pair, and they share one key signature anyway.

_CIRCLE_PC = {
    "C": 0, "B#": 0, "C#": 1, "Db": 1, "D": 2, "D#": 3, "Eb": 3,
    "E": 4, "Fb": 4, "E#": 5, "F": 5, "F#": 6, "Gb": 6, "G": 7,
    "G#": 8, "Ab": 8, "A": 9, "A#": 10, "Bb": 10, "B": 11, "Cb": 11,
}


def _circle_pos_of_key(key: str) -> Optional[int]:
    """Position on the circle of fifths (C=0, G=1, D=2 … F=11), or None."""
    m = re.match(r"^([A-G][b#]?)(.*)$", (key or "").strip())
    if not m:
        return None
    pc = _CIRCLE_PC.get(m.group(1))
    if pc is None:
        return None
    rest = m.group(2).lower()
    if rest.startswith("m") and not rest.startswith("maj"):
        pc = (pc + 3) % 12  # relative major
    return (pc * 7) % 12


def _track_circle_key(path: str) -> str:
    """Read-only lookup in the in-memory chord index (no disk stat, no write)."""
    try:
        from chord_cache import get_chord_meta
        return get_chord_meta(path or "").get("chord_key") or ""
    except Exception:
        return ""


def _circle_order_tracks(tracks: list[dict], seed: str, start: str = "") -> list[dict]:
    """Order tracks key-group by key-group around the circle of fifths.

    Deterministic for a given (seed, start, chord index): the player rebuilds
    the queue from the URL on every page load. Group order starts at the key of
    ``start`` (else C); inside a group the order is a seeded shuffle with
    ``start`` first. Tracks without a key go last.
    """
    groups: dict[int, list[dict]] = {}
    unknown: list[dict] = []
    start_pos = None
    for t in tracks:
        key = _track_circle_key(t.get("path", ""))
        pos = _circle_pos_of_key(key)
        item = dict(t, key=key) if key else dict(t)
        if pos is None:
            unknown.append(item)
            continue
        groups.setdefault(pos, []).append(item)
        if start and t.get("path") == start:
            start_pos = pos

    def _rng(tag: str) -> random.Random:
        digest = hashlib.sha256(f"{seed or 'livechord'}|{tag}".encode("utf-8")).hexdigest()
        return random.Random(int(digest[:16], 16))

    first = start_pos if start_pos is not None else 0
    ordered: list[dict] = []
    for step in range(12):
        pos = (first + step) % 12
        bucket = groups.get(pos)
        if not bucket:
            continue
        bucket = list(bucket)
        _rng(str(pos)).shuffle(bucket)
        if start and pos == start_pos:
            bucket = _move_to_front(bucket, start)
        ordered.extend(bucket)
    unk = list(unknown)
    _rng("unknown").shuffle(unk)
    return ordered + unk


def _tracks_from_cache_for_folder(folder_path: str) -> list[dict]:
    from data_cache import get_library_tracks
    return [
        _queue_track(t)
        for t in get_library_tracks()
        if t.get("path") and _path_in_folder(t.get("path", ""), folder_path)
    ]


def _tracks_from_fs_for_folder(folder_path: str) -> list[dict]:
    roots = get_music_roots()
    root_idx, browse_rel = _split_root_rel(folder_path)
    if root_idx >= len(roots):
        raise HTTPException(status_code=404, detail="音樂庫索引不存在")

    root = roots[root_idx]
    target = os.path.join(root, browse_rel) if browse_rel else root
    target = _safe_path(target)
    if not os.path.isdir(target):
        raise HTTPException(status_code=404, detail="目錄不存在")

    prefix = f"@{root_idx}/" if root_idx > 0 else ""
    tracks = []
    skip_dirs = {".", "_", "#recycle", "@eaDir", "@tmp", "#snapshot"}
    for dirpath, dirnames, filenames in os.walk(target):
        dirnames[:] = [
            d for d in dirnames
            if not d.startswith(".")
            and not d.startswith("_")
            and d not in skip_dirs
        ]
        for name in filenames:
            if not _is_supported_audio(name):
                continue
            full = os.path.join(dirpath, name)
            inner_rel = os.path.relpath(full, root).replace("\\", "/")
            rel = prefix + inner_rel
            tracks.append({
                "path": rel,
                "name": name,
                "title": os.path.splitext(name)[0],
                "artist": "",
                "album": "",
                "duration": 0,
            })
    return tracks


def _tracks_for_source(source: str, path: str, group_id: str, style: str) -> tuple[str, list[dict]]:
    if source == "folder":
        label = path or "Music"
        tracks = _tracks_from_cache_for_folder(path)
        if not tracks:
            tracks = _tracks_from_fs_for_folder(path)
        return label, tracks

    if source == "group":
        from data_cache import get_library_tracks
        from library_groups import filter_tracks_by_group, list_groups
        groups = list_groups()
        group = next((g for g in groups if g.get("group_id") == group_id), None)
        label = (group or {}).get("label") or group_id
        tracks = [_queue_track(t) for t in filter_tracks_by_group(get_library_tracks(), group_id)]
        if not tracks and group and group.get("path_prefix") is not None:
            tracks = _tracks_from_fs_for_folder(str(group.get("path_prefix") or "").rstrip("/"))
        return label, tracks

    if source == "jam":
        try:
            from jam_tracks_api import jam_style_tracks
            raw_tracks = jam_style_tracks(style)
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=503, detail=f"Jam tracks unavailable: {exc}")
        return style or "Jam", [_queue_track(t) for t in raw_tracks if t.get("path")]

    raise HTTPException(status_code=400, detail="不支援的播放清單來源")


def _favorite_queue_tracks(username: str) -> list[dict]:
    """The user's favorites in their saved order (newest first), titled from
    the library cache. ``__hash/`` favorites (processed uploads) are left
    out: the queue navigates by ``?path=``, which cannot open them."""
    from data_cache import get_library_tracks
    from user_api import _get_user_file, _read_json
    favs = _read_json(_get_user_file(username, "favorites.json"), {"favorites": []})
    paths = [str(f.get("path") or "").replace("\\", "/") for f in favs.get("favorites", [])]
    paths = [p for p in paths if p and not p.startswith("__hash/")]
    wanted = set(paths)
    lib = {}
    for t in get_library_tracks():
        tp = (t.get("path") or "").replace("\\", "/")
        if tp in wanted:
            lib[tp] = t
    return [_queue_track(lib.get(p) or {"path": p}) for p in paths]


def _move_to_front(tracks: list[dict], path: str) -> list[dict]:
    i = next((k for k, t in enumerate(tracks) if t.get("path") == path), -1)
    if i <= 0:
        return tracks
    return [tracks[i]] + tracks[:i] + tracks[i + 1:]


@router.get("/playlist")
def playlist(
    source: str = Query(default="folder"),
    path: str = Query(default=""),
    group_id: str = Query(default=""),
    style: str = Query(default=""),
    mode: str = Query(default="sequential"),
    seed: str = Query(default=""),
    start: str = Query(default="", description="Shuffle/circle only: put this track first (circle: also the starting key)"),
    limit: int = Query(default=10000, ge=1, le=20000),
    request: Request = None,
    authorization: str = Header(None),
    _=Depends(_check_browse_access),
):
    """Build a playable queue for folders, library groups, jam styles, or the
    caller's favorites.

    ``start`` (shuffle only) moves that track to the front, so the player's
    Random button can reshuffle what comes next while the current song stays
    at index 0 — every later page load passes the same seed + start and
    rebuilds the identical order."""
    if source not in {"folder", "group", "jam", "favorites"}:
        raise HTTPException(status_code=400, detail="不支援的播放清單來源")
    if mode not in {"sequential", "shuffle", "circle"}:
        raise HTTPException(status_code=400, detail="不支援的播放模式")
    if source == "favorites":
        from auth_api import get_current_user
        username = get_current_user(request, authorization)
        label = "Favorites"
        tracks = _favorite_queue_tracks(username)  # keep the user's own order
    else:
        label, tracks = _tracks_for_source(source, path, group_id, style)
        tracks = _sort_queue_tracks(tracks)
    total = len(tracks)
    queue_seed = seed or f"{source}:{path}:{group_id}:{style}:{mode}"
    if mode == "shuffle":
        tracks = _shuffle_queue_tracks(tracks, queue_seed)
        if start:
            tracks = _move_to_front(tracks, start)
    elif mode == "circle":
        tracks = _circle_order_tracks(tracks, queue_seed, start)
    tracks = tracks[:limit]
    return {
        "source": source,
        "path": path,
        "group_id": group_id,
        "style": style,
        "label": label,
        "mode": mode,
        "seed": queue_seed,
        "start": start if mode in ("shuffle", "circle") else "",
        "total": total,
        "tracks": tracks,
    }


# ---------------------------------------------------------------------------
# search
# ---------------------------------------------------------------------------

def _is_admin_request(authorization: str) -> bool:
    if not authorization:
        return False
    token = authorization.replace("Bearer ", "")
    import sqlite3
    db = Path(__file__).parent.parent / "data" / "users.db"
    try:
        with sqlite3.connect(db, timeout=10) as conn:
            row = conn.execute("SELECT is_admin FROM users WHERE token=?", (token,)).fetchone()
            return bool(row and row[0] == 1)
    except Exception:
        return False


def _resolve_username_soft(authorization: Optional[str]) -> Optional[str]:
    """Best-effort token → username; returns None instead of raising when the
    token is missing/invalid. Used by search so unauthenticated personal-mode
    requests just skip the user-uploads branch instead of 401'ing."""
    if not authorization:
        return None
    try:
        import sqlite3
        from auth_api import DB_PATH
        token = authorization.replace("Bearer ", "")
        with sqlite3.connect(DB_PATH, timeout=10) as conn:
            row = conn.execute("SELECT username FROM users WHERE token=?", (token,)).fetchone()
            return row[0] if row else None
    except Exception:
        return None


@router.get("/search")
def search(q: str = Query(default=""), authorization: str = Header(None)):
    """搜尋音樂庫（從快取索引）+ 使用者自己的上傳分析結果（優先）"""
    if not q or len(q.strip()) < 1:
        return {"results": []}

    q_lower = q.strip().lower()
    # 將查詢字串依非字元切成 token，容忍 "Artist - Title" / 大小寫 / 標點變化
    q_tokens = [tok for tok in re.split(r"\W+", q_lower, flags=re.UNICODE) if tok]

    # ─── User's own uploads / YT analyses come FIRST ────────────────────────
    user_uploads = []
    username = _resolve_username_soft(authorization)
    if username and q_tokens:
        try:
            import sqlite3
            from process_queue import AUDIT_DB_PATH, CHORDS_DIR
            with sqlite3.connect(AUDIT_DB_PATH, timeout=10) as conn:
                conn.row_factory = sqlite3.Row
                rows = conn.execute(
                    "SELECT result_hash, title, chord_count, source_type FROM process_audit "
                    "WHERE username=? AND status='done' AND result_hash!='' "
                    "ORDER BY id DESC LIMIT 50",
                    (username,),
                ).fetchall()
            seen_hashes = set()
            for r in rows:
                rh = r["result_hash"]
                if rh in seen_hashes:
                    continue
                title = (r["title"] or "").lower()
                if not title:
                    continue
                if not all(tok in title for tok in q_tokens):
                    continue
                # Self-heal: skip audit rows whose chord JSON was deleted.
                if not chord_file_for(rh).is_file():
                    continue
                seen_hashes.add(rh)
                src = (r["source_type"] or "upload").strip()
                album_label = "YouTube 分析" if src == "youtube" else "本機上傳"
                user_uploads.append({
                    "path": f"__hash/{rh}",
                    "hash": rh,
                    "title": r["title"],
                    "artist": "",
                    "album": album_label,
                    "is_user_upload": True,
                    "source_type": src,
                    "has_chords": True,
                    "unique_chords": r["chord_count"] or 0,
                })
                if len(user_uploads) >= 20:
                    break
        except Exception:
            pass  # never fail the whole search over a user-uploads lookup error

    # Beta non-admin: restrict search to user's own uploads / YT analyses.
    # NAS library tracks were chord-analyzed from album masters while users
    # searching on beta are almost always looking for YouTube MV versions;
    # surfacing the library match leads to a "same title, wrong audio
    # length" mismatch that confuses the chord player. Personal (LAN) and
    # beta admins still get full library search below. Public keeps searching
    # the deployed cache because those cards are visible/playable on
    # livechord.org; paths are hash-masked below.
    if is_beta_mode() and not _is_admin_request(authorization):
        return {"results": user_uploads}

    # ─── Library results ────────────────────────────────────────────────────
    if not CACHE_FILE.is_file():
        if _scan_state["running"]:
            return {"results": user_uploads,
                    "error": f"掃描進行中（{_scan_state['progress']} 首），請稍候…"}
        if user_uploads:
            return {"results": user_uploads}
        return {"results": [], "error": "索引尚未建立，請點右上角「掃描」或到管理頁面執行"}

    # (Library search below is admin-only in beta/public — non-admin returned
    # above. `hide_paths` remains for safety in case future routing lands
    # a non-admin call here.)
    hide_paths = not is_personal_mode() and not _is_admin_request(authorization)

    cache = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
    tracks = cache.get("tracks", [])

    library_results = []
    library_cap = max(0, 50 - len(user_uploads))
    for t in tracks:
        fname = os.path.splitext(os.path.basename(t.get('path','')))[0]
        searchable = f"{t.get('title','')} {t.get('artist','')} {t.get('album','')} {fname}".lower()
        if q_tokens and all(tok in searchable for tok in q_tokens):
            if "unique_chords" not in t:
                summary = _get_chord_summary(t.get("path", ""))
                t.update(summary)
            if hide_paths:
                t = {**t, "path": f"__hash/{song_hash(t['path'])}", "hash": song_hash(t["path"])}
            library_results.append(t)
            if len(library_results) >= library_cap:
                break

    return {"results": user_uploads + library_results}


# ---------------------------------------------------------------------------
# track info / stream / cover
# ---------------------------------------------------------------------------

@router.get("/track/info")
def track_info(path: str = Query(...)):
    """取得單曲 metadata"""
    full = _safe_path(resolve_path(path))
    if not os.path.isfile(full):
        raise HTTPException(status_code=404, detail="檔案不存在")
    if not _is_supported_audio(full):
        raise HTTPException(status_code=400, detail="不支援的音訊格式")

    meta = _read_audio_meta(full)
    meta["path"] = path
    meta["has_cover"] = _find_cover(full) is not None

    # 檢查是否有和弦譜
    summary = _get_chord_summary(path)
    meta.update(summary)
    meta["has_chords"] = summary["unique_chords"] > 0

    return meta


@router.get("/track/stream")
def track_stream(request: Request, path: str = Query(...)):
    """串流音訊（支援 HTTP Range — 相容平板瀏覽器）"""
    full = _safe_path(resolve_path(path))
    if not os.path.isfile(full):
        raise HTTPException(status_code=404, detail="檔案不存在")
    if not _is_supported_audio(full):
        raise HTTPException(status_code=400, detail="不支援的音訊格式")

    mime = AUDIO_MIME.get(os.path.splitext(full)[1].lower(), "application/octet-stream")
    file_size = os.path.getsize(full)
    range_header = request.headers.get("range")

    if range_header:
        # 解析 Range: bytes=start-end
        import re
        m = re.match(r"bytes=(\d*)-(\d*)", range_header)
        if not m:
            raise HTTPException(status_code=416, detail="Invalid Range")
        start = int(m.group(1)) if m.group(1) else 0
        end = int(m.group(2)) if m.group(2) else file_size - 1
        end = min(end, file_size - 1)
        if start > end or start >= file_size:
            raise HTTPException(status_code=416, detail="Range Not Satisfiable")
        content_length = end - start + 1

        def iter_range():
            with open(full, "rb") as f:
                f.seek(start)
                remaining = content_length
                while remaining > 0:
                    chunk = min(262144, remaining)  # 256KB chunks
                    data = f.read(chunk)
                    if not data:
                        break
                    remaining -= len(data)
                    yield data

        return StreamingResponse(
            iter_range(),
            status_code=206,
            media_type=mime,
            headers={
                "Content-Range": f"bytes {start}-{end}/{file_size}",
                "Content-Length": str(content_length),
                "Accept-Ranges": "bytes",
                "Cache-Control": "no-cache",
            },
        )

    # 無 Range — 回傳完整檔案（加上 Accept-Ranges 讓平板知道可以用 Range）
    def iter_file():
        with open(full, "rb") as f:
            while True:
                data = f.read(262144)  # 256KB chunks
                if not data:
                    break
                yield data

    return StreamingResponse(
        iter_file(),
        status_code=200,
        media_type=mime,
        headers={
            "Content-Length": str(file_size),
            "Accept-Ranges": "bytes",
            "Cache-Control": "no-cache",
        },
    )


@router.get("/track/cover")
def track_cover(path: str = Query(...)):
    """取得專輯封面（同目錄優先，fallback 到子目錄或音檔內嵌封面）"""
    full = _safe_path(resolve_path(path))

    # 1. 若是目錄：同層封面優先，否則遞迴找第一個子目錄封面
    if os.path.isdir(full):
        cover = _find_cover_in_tree(full)
    elif os.path.isfile(full):
        cover = _find_cover(full)
    else:
        raise HTTPException(status_code=404, detail="路徑不存在")

    if cover:
        return FileResponse(
            cover,
            media_type="image/jpeg",
            headers={
                "Cache-Control": "no-cache, no-store, must-revalidate",
                "Pragma": "no-cache",
                "Expires": "0",
            },
        )

    # 2. 從音檔內嵌封面提取
    if os.path.isfile(full):
        result = _extract_embedded_cover(full)
        if result is not None:
            data, mime = result
            return Response(
                content=data,
                media_type=mime,
                headers={
                    "Cache-Control": "no-cache, no-store, must-revalidate",
                    "Pragma": "no-cache",
                    "Expires": "0",
                },
            )

    raise HTTPException(status_code=404, detail="無封面圖片")


# ---------------------------------------------------------------------------
# library scan — 非同步背景掃描 + 增量模式
# ---------------------------------------------------------------------------

def _request_jam_refresh(reason: str):
    """Jam 器樂 / Christmas lists are built from library_cache — refresh them."""
    try:
        from jam_library_refresh import request_rebuild
        request_rebuild(reason)
    except Exception:
        pass


def _save_cache(tracks: list):
    """將掃描結果存檔（掃描過程中定期呼叫 + 結束時呼叫）"""
    cache = {
        "scan_time": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "total_tracks": len(tracks),
        "tracks": tracks,
    }
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    # 先寫暫存檔再 rename，避免寫入中途被讀到不完整的 JSON
    tmp = CACHE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
    tmp.replace(CACHE_FILE)


_scan_cancel = False          # 設為 True 可中斷掃描

def cancel_scan():
    global _scan_cancel
    _scan_cancel = True

def _scan_worker(mode: str = "incremental"):
    """背景掃描執行緒（節流 I/O，可中斷）"""
    global _scan_cancel
    _scan_cancel = False
    lock = get_task_lock()
    _scan_state.update(
        running=True, progress=0, total_dirs=0,
        new_tracks=0, updated_tracks=0, deleted_tracks=0, mode=mode,
        started_at=time.strftime("%Y-%m-%dT%H:%M:%S"),
        finished_at="", error="",
    )

    try:
        roots = get_music_roots()
        DATA_DIR.mkdir(parents=True, exist_ok=True)

        # 讀取啟用群組（active_groups）— 若有設定，掃描只會走訪這些頂層資料夾
        # 已快取但屬於未啟用群組的條目會被「保留」(不會誤刪也不會重掃)
        try:
            from auto_worker import load_settings
            _settings = load_settings()
            active_groups = set(_settings.get("auto_chord_active_groups", []) or [])
        except Exception:
            active_groups = set()

        # 載入現有快取（增量模式用）
        existing = {}
        if mode == "incremental" and CACHE_FILE.is_file():
            old_cache = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
            for t in old_cache.get("tracks", []):
                existing[t["path"]] = t
        # 保存現有路徑集合，用於偵測刪除
        old_paths = set(existing.keys())

        # 一次 listdir 取代每檔一次的 is_file()（43k+ 檔時省下整輪 stat syscall）
        chords_dir = DATA_DIR / "chords"
        chord_hashes = set()
        if chords_dir.is_dir():
            try:
                chord_hashes = {n[:-5] for n in os.listdir(chords_dir) if n.endswith(".json")}
            except OSError:
                pass

        tracks = []
        seen_paths = set()
        # scandir() 失敗（SMB 斷線、權限錯誤等）的相對路徑前綴集合。
        # 最終 save 時，此前綴之下的舊條目會被保留，避免被當成「已刪除」誤清。
        errored_prefixes: set = set()
        _new_meta_count = 0   # 本輪讀取 metadata 的次數（用於節流）

        def _scan_dir(current_dir: str, current_rel_prefix: str, root_prefix: str):
            nonlocal _new_meta_count
            if _scan_cancel:
                return
            _scan_state["total_dirs"] += 1

            try:
                entries = list(os.scandir(current_dir))
            except OSError:
                errored_prefixes.add(current_rel_prefix)
                return

            # NOTE: 先前會在 music_root 第一層套 active_groups 過濾來節省 SMB I/O，
            # 但這造成「未啟用群組的 track 永遠不會進 library_cache」→ admin UI
            # 看不到未啟用的群組 → 使用者無法勾選/管理。修正後 scan 永遠走訪
            # 所有子資料夾、建立完整 cache；active_groups 過濾改到 detection 端
            # （auto_worker._get_unanalyzed_tracks）套用，確保和弦偵測仍只跑啟用群組。
            dirs = []
            for entry in entries:
                if _scan_cancel:
                    return
                if entry.name.startswith("."):
                    continue

                if entry.is_dir():
                    # 只排除系統 / 同步 / 回收筒等技術目錄。
                    exclude_dirs = {"#recycle", "@eaDir", "@tmp", "#snapshot"}
                    if entry.name in exclude_dirs:
                        continue
                    dirs.append(entry)
                elif entry.is_file() and _is_supported_audio(entry.name):
                    full = entry.path
                    rel = current_rel_prefix + entry.name
                    seen_paths.add(rel)
                    _scan_state["progress"] += 1
                    
                    # 節流：即使是快速的增量掃描，也定期釋放 GIL 以免卡住前端請求 (FastAPI)
                    if _scan_state["progress"] % 250 == 0:
                        time.sleep(0.01)

                    if mode == "incremental" and rel in existing:
                        try:
                            mtime = entry.stat().st_mtime
                            old_mtime = existing[rel].get("mtime", 0)
                            if mtime == old_mtime:
                                tracks.append(existing[rel])
                                continue
                        except OSError:
                            pass
                        _scan_state["updated_tracks"] += 1
                    else:
                        _scan_state["new_tracks"] += 1

                    meta = _read_audio_meta(full)
                    meta["path"] = rel

                    try:
                        meta["mtime"] = entry.stat().st_mtime
                    except OSError:
                        meta["mtime"] = 0

                    # 從目錄結構推斷 genre（去掉 @N/ 前綴）
                    inner_rel = rel[len(root_prefix):] if root_prefix and rel.startswith(root_prefix) else rel
                    genre_parts = inner_rel.split("/")
                    meta["genre"] = meta["genre"] or (genre_parts[0] if len(genre_parts) > 1 else "")

                    meta["has_chords"] = song_hash(rel) in chord_hashes

                    tracks.append(meta)

                    # 節流：每讀 50 個新 metadata 讓出 CPU/IO，避免阻塞 API
                    _new_meta_count += 1
                    if _new_meta_count % 50 == 0:
                        time.sleep(0.05)
                        lock.update_progress(current_item=rel, done=_scan_state["progress"])

                    # 週期存檔：incremental 模式下若還沒遇到新/更新，跳過（純拷貝 7MB 無意義）
                    if len(tracks) % 3000 == 0 and (
                        mode != "incremental"
                        or _scan_state["new_tracks"] + _scan_state["updated_tracks"] > 0
                    ):
                        merged = list(tracks)
                        for old_rel, old_t in existing.items():
                            if old_rel not in seen_paths:
                                merged.append(old_t)
                        _save_cache(merged)

            for d in dirs:
                _scan_dir(d.path, current_rel_prefix + d.name + "/", root_prefix)

        for root_idx, root in enumerate(roots):
            if _scan_cancel:
                break
            prefix = f"@{root_idx}/" if root_idx > 0 else ""
            if not os.path.isdir(root):
                try:
                    from auto_worker import add_log
                    add_log("INFO", f"  跳過 [{root_idx+1}/{len(roots)}]（路徑無法存取）：{root}")
                except Exception:
                    pass
                continue

            try:
                from auto_worker import add_log
                add_log("INFO", f"  → 開始掃描 [{root_idx+1}/{len(roots)}]：{root}")
            except Exception:
                pass
            before_progress = _scan_state.get("progress", 0)
            _scan_dir(root, prefix, prefix)
            try:
                from auto_worker import add_log
                scanned = _scan_state.get("progress", 0) - before_progress
                add_log("INFO", f"  ← 完成 [{root_idx+1}/{len(roots)}]：{root}（走訪 {scanned} 首）")
            except Exception:
                pass

        # 保留：
        # (1) 未啟用群組的既有條目 — 本輪不會走訪，完整保留避免誤刪
        # (2) 啟用群組但所屬目錄 scandir 失敗 — SMB 斷線/權限錯誤時，
        #     不能把整個目錄視為「已刪除」而清掉；保留舊條目等下次掃描
        if active_groups or errored_prefixes:
            try:
                from library_groups import _split_group
                preserved = 0
                preserved_errored = 0
                for old_rel, old_t in existing.items():
                    if old_rel in seen_paths:
                        continue
                    r_idx, label, _ = _split_group(old_rel)
                    gid = f"@{r_idx}/{label}"
                    keep = False
                    if active_groups and gid not in active_groups:
                        keep = True
                    elif errored_prefixes and any(
                        old_rel.startswith(p) for p in errored_prefixes
                    ):
                        keep = True
                        preserved_errored += 1
                    if keep:
                        tracks.append(old_t)
                        seen_paths.add(old_rel)
                        preserved += 1
                if preserved:
                    _scan_state["preserved_tracks"] = preserved
                if preserved_errored:
                    _scan_state["preserved_errored"] = preserved_errored
            except Exception:
                pass

        # 計算刪除的曲目數
        deleted = old_paths - seen_paths

        # 只在實際有變動時才重寫 cache 檔。沒變動就保持 mtime 不變，
        # 讓 data_cache.get_library_cache 的 mtime 比對命中，避免下次 admin
        # 載入時白白重 parse 50MB JSON。
        changed = (_scan_state["new_tracks"] > 0
                   or _scan_state["updated_tracks"] > 0
                   or len(deleted) > 0)
        if changed or not CACHE_FILE.is_file():
            _save_cache(tracks)
            try:
                from data_cache import invalidate_library_cache
                invalidate_library_cache()
            except Exception:
                pass
            if changed:
                _request_jam_refresh("library scan")

        _scan_state["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        _scan_state["deleted_tracks"] = len(deleted)

    except Exception as e:
        _scan_state["error"] = str(e)
    finally:
        _scan_state["running"] = False


def _scan_thread_entry(mode: str):
    """執行緒進入點：跑 worker 完成後釋放 task_lock。"""
    try:
        _scan_worker(mode)
    finally:
        get_task_lock().release()


def _start_scan(mode: str) -> dict:
    if mode not in ("full", "incremental"):
        mode = "incremental"

    lock = get_task_lock()
    if not lock.try_acquire("SCAN", "ALL"):
        cur = lock.status() or {}
        return {
            "ok": False,
            "message": f"後台正在處理 {cur.get('kind', '')} ({cur.get('scope', '')})，請稍候",
            "progress": _scan_state["progress"],
        }

    t = threading.Thread(target=_scan_thread_entry, args=(mode,), daemon=True)
    t.start()
    return {"ok": True, "message": f"背景掃描已啟動（{mode}模式）"}


@router.post("/library/scan")
async def library_scan(mode: str = Query(default="incremental")):
    """
    啟動背景掃描。
    mode=full: 全部重新掃描（忽略快取）
    mode=incremental: 增量掃描（只讀取新增/修改的檔案）
    """
    return _start_scan(mode)


@router.get("/library/scan")
async def library_scan_get(mode: str = Query(default="incremental")):
    """GET 相容：同 POST（方便瀏覽器/批次檔呼叫）"""
    return _start_scan(mode)


@router.get("/library/scan/status")
async def library_scan_status():
    """查詢掃描進度"""
    return {
        "running": _scan_state["running"],
        "mode": _scan_state["mode"],
        "progress": _scan_state["progress"],
        "total_dirs": _scan_state["total_dirs"],
        "new_tracks": _scan_state["new_tracks"],
        "updated_tracks": _scan_state["updated_tracks"],
        "deleted_tracks": _scan_state.get("deleted_tracks", 0),
        "started_at": _scan_state["started_at"],
        "finished_at": _scan_state["finished_at"],
        "error": _scan_state["error"],
    }


from personal_mode import require_personal_mode


@router.get("/settings", dependencies=[Depends(require_personal_mode)])
def get_settings():
    return {"music_roots": get_music_roots()}

@router.post("/settings", dependencies=[Depends(require_personal_mode)])
async def update_settings(request: Request):
    payload = await request.json()
    # 新格式：music_roots 列表
    new_roots = payload.get("music_roots")
    if new_roots and isinstance(new_roots, list):
        try:
            set_music_roots(new_roots)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
    # 舊格式相容：music_root 字串
    elif payload.get("music_root"):
        try:
            set_music_roots([payload["music_root"]])
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True, "music_roots": get_music_roots()}


@router.get("/library/stats")
async def library_stats():
    """取得庫統計"""
    result = {"indexed": False, "total_tracks": 0, "scan_time": ""}

    if CACHE_FILE.is_file():
        cache = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
        result.update({
            "indexed": True,
            "total_tracks": cache.get("total_tracks", 0),
            "scan_time": cache.get("scan_time", ""),
        })

    # 附加掃描狀態
    result["scan_running"] = _scan_state["running"]
    if _scan_state["running"]:
        result["scan_progress"] = _scan_state["progress"]

    return result
