"""Score the AI chords / bar grid / sections against human ground truth.

Ground truth = what users saved by hand or imported:
  data/users/<u>/chords/<hash>.json          chord version (human_source.kind
                                               = chart_import, else a hand edit)
  data/users/<u>/human_sections/<hash>.json  phrase sections (sheet_import /
                                               hand edit)

For every such song the AI side is recomputed as the player serves it:
chords = official file raw and after apply_serve_pipeline, bars = served
downbeats vs the chart's bar lines, sections = compute_sections with no
human file. Results are grouped by source kind — hand edits start from the
AI version, so they agree with it by construction and are reported apart.

    python tools/eval_ground_truth.py                 # NUC data (V:\\backend)
    python tools/eval_ground_truth.py --backend backend --user admin

Writes <data>/logs/ground_truth_eval_<ts>.json and appends one summary line
to <data>/logs/ground_truth_history.jsonl so runs can be compared over time.
Read-only on everything else.
"""

from __future__ import annotations

import argparse
import copy
import json
import statistics
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def _setup(backend: Path):
    sys.path.insert(0, str(backend))
    import ai_api  # noqa: F401  (DATA_DIR resolves next to this backend)
    return ai_api


def _mean(vals):
    vals = [v for v in vals if v is not None]
    return round(statistics.mean(vals), 4) if vals else None


def eval_chords(ai_api, user_file: Path, gt_mod) -> dict:
    from chord_api import apply_serve_pipeline
    from chord_cache import chord_file_for
    human = json.loads(user_file.read_text(encoding="utf-8"))
    h = user_file.stem
    src = human.get("human_source") or {}
    row = {"hash": h, "path": human.get("path"), "kind": src.get("kind") or "hand_edit",
           "edited": bool(src.get("edited_at"))}
    official = chord_file_for(h)
    if not official.is_file():
        row["skip"] = "no official chord file"
        return row
    raw = json.loads(official.read_text(encoding="utf-8"))
    served = copy.deepcopy(raw)
    apply_serve_pipeline(served, official, human.get("path") or raw.get("path") or "")
    hc = human.get("chords") or []
    beat = gt_mod.median_beat(served.get("beats") or raw.get("beats") or []) or 0.5
    tol = 0.25 * beat
    t0 = min(float(c["time"]) for c in hc)
    t1 = max(float(c.get("end") or c["time"]) for c in hc)
    ref_changes = gt_mod.change_times(hc, t0, t1)
    for name, ai in (("raw", raw), ("served", served)):
        row[name] = {
            **gt_mod.chord_agreement(hc, ai.get("chords") or []),
            "changes": gt_mod.boundary_f(ref_changes, gt_mod.change_times(ai.get("chords") or [], t0, t1), tol),
        }
    bars = [t for t in src.get("bar_times") or [] if t0 - tol <= t <= t1]
    if bars:
        est = served.get("bars") or served.get("downbeats") or []
        row["bars"] = gt_mod.boundary_f(bars, [t for t in est if t0 - tol <= t <= t1 + tol], tol)
    row["tol_s"] = round(tol, 3)
    return row


def eval_sections(ai_api, sec_file: Path, gt_mod, empty_dir: str) -> dict:
    from chord_cache import chord_file_for
    human = json.loads(sec_file.read_text(encoding="utf-8"))
    h = sec_file.stem
    src = human.get("human_source") or {}
    row = {"hash": h, "path": human.get("path"), "kind": src.get("kind") or "hand_edit",
           "edited": bool(src.get("edited_at"))}
    official = chord_file_for(h)
    if not official.is_file():
        row["skip"] = "no official chord file"
        return row
    data = json.loads(official.read_text(encoding="utf-8"))
    algo = ai_api.compute_sections(data, official, h, human.get("path"), empty_dir)
    beat = gt_mod.median_beat(data.get("beats") or []) or 0.5
    hs = human.get("sections") or []
    # Sections under 4 s (sub-second slivers left by old auto-imports) are not
    # phrase answers; report such files apart so they do not swamp the score.
    if any(float(s.get("end", 0)) - float(s.get("start", 0)) < 4.0 for s in hs):
        row["kind"] += " (noisy)"
    row["one_beat"] = gt_mod.section_agreement(hs, algo.get("sections") or [], tol=beat)["boundary"]
    s3 = gt_mod.section_agreement(hs, algo.get("sections") or [], tol=3.0)
    row["three_s"], row["type_share"] = s3["boundary"], s3["type_share"]
    return row


def _summ(rows, keys):
    out = {}
    for kind in sorted({r["kind"] for r in rows if "skip" not in r}):
        rs = [r for r in rows if r["kind"] == kind and "skip" not in r]
        d = {"songs": len(rs)}
        for label, get in keys:
            d[label] = _mean(get(r) for r in rs)
        out[kind] = d
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    default_backend = Path("V:/backend") if Path("V:/backend/ai_api.py").is_file() else REPO / "backend"
    ap.add_argument("--backend", type=Path, default=default_backend)
    ap.add_argument("--user", help="only this user's folder")
    ap.add_argument("--no-write", action="store_true", help="print only")
    args = ap.parse_args()

    ai_api = _setup(args.backend.resolve())
    from ai import ground_truth_eval as gt_mod
    data_dir = Path(ai_api.DATA_DIR)
    users = sorted(p for p in (data_dir / "users").iterdir() if p.is_dir() and (not args.user or p.name == args.user))

    chord_rows, sec_rows = [], []
    with tempfile.TemporaryDirectory() as empty:
        for u in users:
            for f in sorted((u / "chords").glob("*.json")):
                try:
                    chord_rows.append({"user": u.name, **eval_chords(ai_api, f, gt_mod)})
                except Exception as exc:  # noqa: BLE001 — one bad file must not stop the run
                    chord_rows.append({"user": u.name, "hash": f.stem, "kind": "?", "skip": f"error: {exc}"})
            for f in sorted((u / "human_sections").glob("*.json")):
                try:
                    sec_rows.append({"user": u.name, **eval_sections(ai_api, f, gt_mod, empty)})
                except Exception as exc:  # noqa: BLE001
                    sec_rows.append({"user": u.name, "hash": f.stem, "kind": "?", "skip": f"error: {exc}"})

    summary = {
        "chords": _summ(chord_rows, [
            ("raw_majmin", lambda r: r["raw"]["majmin"]),
            ("served_root", lambda r: r["served"]["root"]),
            ("served_majmin", lambda r: r["served"]["majmin"]),
            ("served_exact", lambda r: r["served"]["exact"]),
            ("served_change_f", lambda r: r["served"]["changes"]["f"]),
            ("bars_f", lambda r: (r.get("bars") or {}).get("f")),
        ]),
        "sections": _summ(sec_rows, [
            ("boundary_f_1beat", lambda r: r["one_beat"]["f"]),
            ("boundary_f_3s", lambda r: r["three_s"]["f"]),
            ("type_share", lambda r: r["type_share"]),
        ]),
        "skipped": {"chords": sum("skip" in r for r in chord_rows), "sections": sum("skip" in r for r in sec_rows)},
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    for r in chord_rows + sec_rows:
        if "skip" in r:
            print(f"  skipped {r.get('user')}/{r['hash']}: {r['skip']}")

    if not args.no_write:
        logs = data_dir / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        ts = time.strftime("%Y%m%d_%H%M%S")
        report = logs / f"ground_truth_eval_{ts}.json"
        report.write_text(json.dumps({"at": ts, "summary": summary, "chords": chord_rows, "sections": sec_rows},
                                     ensure_ascii=False, indent=2), encoding="utf-8")
        with open(logs / "ground_truth_history.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"at": ts, **summary}, ensure_ascii=False) + "\n")
        print(f"report: {report}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
