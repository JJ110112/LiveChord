"""scan+fix: each fixable row is fixed right after its analysis, not after the full scan."""
import os
import sys
import types
from concurrent.futures import Future

BACKEND = os.path.join(os.path.dirname(__file__), "..", "backend")
sys.path.insert(0, BACKEND)

import tuning_fix_queue as tq  # noqa: E402

_REAL_RUN_FIX = tq._run_fix   # other tests replace tq._run_fix with fakes


class _InlinePool:
    def __init__(self, log):
        self.log, self.inflight, self.max_inflight = log, 0, 0

    def submit(self, fn, *a):
        f = Future()
        self.inflight += 1
        self.max_inflight = max(self.max_inflight, self.inflight)
        f.set_result(fn(*a))
        self.inflight -= 1
        return f


def _setup(monkeypatch_dict, tracks, analyses, log, tmp_report):
    sys.modules["config"] = types.SimpleNamespace(resolve_path=lambda p: "/nonexistent/" + p)
    sys.modules["data_cache"] = types.SimpleNamespace(get_library_tracks=lambda: tracks)
    pool = _InlinePool(log)
    tq._get_pool = lambda: pool
    tq._sub_analyze = lambda full: (log.append(("analyze", full.split("/", 2)[2])),
                                    analyses[full.split("/", 2)[2]])[1]
    tq.SCAN_REPORT = tmp_report
    return pool


def test_scan_fix_interleaves_and_counts(tmp_path):
    tracks = [{"path": f"@1/s{i}.flac"} for i in range(30)]
    analyses = {}
    for i, t in enumerate(tracks):
        if i % 3 == 0:
            analyses[t["path"]] = {"fixable": True, "reason": "stable_offset", "offset_cents": 20}
        elif i % 3 == 1:
            analyses[t["path"]] = {"fixable": False, "reason": "in_tune", "offset_cents": 1}
        else:
            analyses[t["path"]] = {"fixable": True, "reason": "stable_offset", "offset_cents": -15}
    log = []
    _setup(None, tracks, analyses, log, tmp_path / "scan.json")

    def fake_fix(rec):
        log.append(("fix", rec.path))
        if rec.path.endswith("s2.flac"):
            raise RuntimeError("boom")
        if rec.path.endswith("s5.flac"):
            rec.status, rec.result = tq.SKIPPED, {"reason": "human_data"}

    tq._run_fix = fake_fix
    rec = tq._Record(id="t1", kind="scan", path="@1/", autofix=True)
    tq._run_scan(rec)

    assert rec.progress == rec.total == 30
    # 10 fixable-0 rows + 10 fixable-2 rows = 20 fixes attempted; s2 fails, s5 skipped
    assert rec.fixed + rec.fix_skipped + rec.fix_failed == 20
    assert rec.fix_failed == 1 and rec.fix_skipped == 1 and rec.fixed == 18
    # interleaving: first fix happens before the last analyze
    first_fix = next(i for i, e in enumerate(log) if e[0] == "fix")
    last_analyze = max(i for i, e in enumerate(log) if e[0] == "analyze")
    assert first_fix < last_analyze
    assert rec.result["fixed"] == 18 and rec.result["fix_failed"] == 1
    import json
    rep = json.loads((tmp_path / "scan.json").read_text(encoding="utf-8"))
    assert rep["partial"] is False and rep["scanned"] == 30
    by = {r["path"]: r for r in rep["rows"]}
    assert by["@1/s0.flac"]["corrected"] is True and by["@1/s0.flac"]["fix"] == "done"
    assert by["@1/s2.flac"]["fix"].startswith("error")
    assert by["@1/s1.flac"].get("fix") is None


def test_scan_without_autofix_never_fixes(tmp_path):
    tracks = [{"path": f"@1/a{i}.flac"} for i in range(5)]
    analyses = {t["path"]: {"fixable": True, "reason": "stable_offset", "offset_cents": 9}
                for t in tracks}
    log = []
    _setup(None, tracks, analyses, log, tmp_path / "scan.json")
    tq._run_fix = lambda rec: log.append(("fix", rec.path))
    rec = tq._Record(id="t2", kind="scan", path="@1/")
    tq._run_scan(rec)
    assert not [e for e in log if e[0] == "fix"]


def test_quarter_tone_needs_direction(tmp_path):
    tracks = [{"path": "@1/q.flac"}]
    analyses = {"@1/q.flac": {"fixable": False, "reason": "ambiguous_quarter_tone",
                              "offset_cents": 48}}
    for direction, expect in (("", 0), ("down", 1)):
        log = []
        _setup(None, tracks, analyses, log, tmp_path / "scan.json")
        tq._run_fix = lambda rec, log=log: log.append(("fix", rec.path))
        rec = tq._Record(id="t3", kind="scan", path="@1/", autofix=True, direction=direction)
        tq._run_scan(rec)
        assert len([e for e in log if e[0] == "fix"]) == expect


def test_window_bounds_pool_submissions(tmp_path):
    """Analyses are submitted lazily: never more than _SCAN_WINDOW(+1) outstanding."""
    tracks = [{"path": f"@1/w{i}.flac"} for i in range(50)]
    analyses = {t["path"]: {"fixable": False, "reason": "in_tune", "offset_cents": 0}
                for t in tracks}

    class _Deferred:
        def __init__(self, pool, fn, a):
            self.pool, self.fn, self.a = pool, fn, a

        def result(self):
            self.pool.outstanding -= 1
            return self.fn(*self.a)

    class _DeferredPool:
        outstanding = 0
        peak = 0

        def submit(self, fn, *a):
            self.outstanding += 1
            self.peak = max(self.peak, self.outstanding)
            return _Deferred(self, fn, a)

    log = []
    _setup(None, tracks, analyses, log, tmp_path / "scan.json")
    pool = _DeferredPool()
    tq._get_pool = lambda: pool
    rec = tq._Record(id="t4", kind="scan", path="@1/")
    tq._run_scan(rec)
    assert rec.progress == 50
    assert pool.peak <= tq._SCAN_WINDOW + 1, pool.peak
    assert pool.outstanding == 0


def test_scan_skips_corrected_and_reuses_previous_report(tmp_path):
    import json
    import time
    root = tmp_path / "lib"
    root.mkdir()
    names = ["done", "same", "changed", "fresh", "errored"]
    for n in names:
        (root / f"{n}.flac").write_bytes(b"x")
    (root / "done.flac.bak").write_bytes(b"x")
    # 'changed' was modified after the previous report was written
    old_at = time.time() - 1000
    for n in ("done", "same", "errored"):
        os.utime(root / f"{n}.flac", (old_at - 500, old_at - 500))
    report = tmp_path / "scan.json"
    report.write_text(json.dumps({"prefix": "@1/", "partial": False, "at": int(old_at), "rows": [
        {"path": "@1/same.flac", "offset_cents": 17, "spread_cents": 2, "fixable": False,
         "reason": "in_tune", "corrected": False},
        {"path": "@1/changed.flac", "offset_cents": 99, "fixable": True, "reason": "stable_offset"},
        {"path": "@1/errored.flac", "offset_cents": None, "fixable": False,
         "reason": "error: boom"},
    ]}), encoding="utf-8")

    tracks = [{"path": f"@1/{n}.flac"} for n in names]
    analyzed = []
    sys.modules["config"] = types.SimpleNamespace(
        resolve_path=lambda p: str(root / p.split("/", 1)[1]))
    sys.modules["data_cache"] = types.SimpleNamespace(get_library_tracks=lambda: tracks)
    tq.SCAN_REPORT = report
    tq._get_pool = lambda: _InlinePool([])
    tq._sub_analyze = lambda full: (analyzed.append(os.path.basename(full)),
                                    {"fixable": False, "reason": "in_tune", "offset_cents": 0})[1]
    rec = tq._Record(id="t5", kind="scan", path="@1/")
    tq._run_scan(rec)

    assert sorted(analyzed) == ["changed.flac", "errored.flac", "fresh.flac"]
    assert rec.skipped_done == 1 and rec.reused == 1
    rows = {r["path"]: r for r in json.loads(report.read_text(encoding="utf-8"))["rows"]}
    assert rows["@1/done.flac"]["corrected"] is True
    assert rows["@1/done.flac"]["reason"] == "already_corrected"
    assert rows["@1/same.flac"]["offset_cents"] == 17      # reused, not re-measured
    assert rows["@1/changed.flac"]["offset_cents"] == 0    # re-analyzed


def test_nearest_direction_picks_smaller_shift():
    src = open(os.path.join(BACKEND, "ai", "tuning_detect.py"), encoding="utf-8").read()
    start = src.index("def forced_correction_cents")
    end = src.index("def _copy_flac_tags")
    ns = {}
    exec(src[start:end], ns)
    f = ns["forced_correction_cents"]
    assert f(-46.0, "nearest") == -46.0      # raise 46 cents (not lower 54)
    assert f(46.0, "nearest") == 46.0        # lower 46 cents (not raise 54)
    assert f(-50.0, "nearest") == 50.0       # tie -> down
    assert f(-46.0, "up") == -46.0 and f(-46.0, "down") == 54.0
    assert abs(f(-48, "nearest")) <= 50 and abs(f(49.7, "nearest")) <= 50
    try:
        f(10, "sideways")
        raise AssertionError("expected ValueError")
    except ValueError:
        pass


def test_scan_fix_accepts_nearest_direction(tmp_path):
    tracks = [{"path": "@1/q.flac"}]
    analyses = {"@1/q.flac": {"fixable": False, "reason": "ambiguous_quarter_tone",
                              "offset_cents": -46}}
    log = []
    _setup(None, tracks, analyses, log, tmp_path / "scan.json")
    tq._run_fix = lambda rec: log.append(("fix", rec.path, rec.direction))
    rec = tq._Record(id="t6", kind="scan", path="@1/", autofix=True, direction="nearest")
    tq._run_scan(rec)
    assert ("fix", "@1/q.flac", "nearest") in log


def test_scale_times_stretches_timestamps_and_slows_bpm():
    f = 1.027
    src = {"bpm": 100.0, "key": "C", "chords": [{"time": 10.0, "end": 12.0, "chord": "Am"}],
           "beats": [0.0, 0.6], "downbeats": [2.2], "tempo_curve": [{"t": 1.0, "bpm": 100.0}],
           "sections": [{"type": "verse", "start": 4.0, "end": 8.0}], "capo": 0}
    out = tq._scale_times(src, f)
    assert out["chords"][0]["time"] == round(10.0 * f, 3) and out["chords"][0]["end"] == round(12.0 * f, 3)
    assert out["chords"][0]["chord"] == "Am" and out["key"] == "C" and out["capo"] == 0
    assert out["beats"] == [0.0, round(0.6 * f, 3)] and out["downbeats"] == [round(2.2 * f, 3)]
    assert out["tempo_curve"][0]["t"] == round(1.0 * f, 3)
    assert out["bpm"] == round(100.0 / f, 1) and out["tempo_curve"][0]["bpm"] == round(100.0 / f, 1)
    assert out["sections"][0]["start"] == round(4.0 * f, 3)
    assert src["chords"][0]["time"] == 10.0          # input untouched


def test_scale_human_data_backs_up_and_survives_bad_file(tmp_path):
    import json
    tq.DATA_DIR = tmp_path / "data"
    tq.PRETUNE_DIR = tq.DATA_DIR / "tuning_pretune"
    h = "abcdef123456"
    (tq.DATA_DIR / "human_sections").mkdir(parents=True)
    (tq.DATA_DIR / "users" / "u1" / "chords").mkdir(parents=True)
    (tq.DATA_DIR / "users" / "u2" / "chords").mkdir(parents=True)
    (tq.DATA_DIR / "human_feedback").mkdir(parents=True)
    g = tq.DATA_DIR / "human_sections" / f"{h}.json"
    g.write_text(json.dumps({"sections": [{"type": "intro", "start": 0, "end": 10.0}]}), encoding="utf-8")
    u1 = tq.DATA_DIR / "users" / "u1" / "chords" / f"{h}.json"
    u1.write_text(json.dumps({"bpm": 90.0, "chords": [{"time": 20.0, "end": 22.0, "chord": "C"}]}),
                  encoding="utf-8")
    bad = tq.DATA_DIR / "users" / "u2" / "chords" / f"{h}.json"
    bad.write_text("{not json", encoding="utf-8")
    (tq.DATA_DIR / "human_feedback" / f"{h}_x.json").write_text("{}", encoding="utf-8")

    res = tq._scale_human_data(h, 1.05)
    assert sorted(res["scaled"]) == [f"human_sections/{h}.json", f"users/u1/chords/{h}.json"]
    assert len(res["errors"]) == 1 and "u2" in res["errors"][0]
    assert res["unscaled"] == [f"{h}_x.json"]          # unknown layout: reported, not touched
    assert json.loads(g.read_text(encoding="utf-8"))["sections"][0]["end"] == 10.5
    assert json.loads(u1.read_text(encoding="utf-8"))["chords"][0]["time"] == 21.0
    # originals are backed up under the SAME relative path, which is where revert puts them back
    b = tq.PRETUNE_DIR / h / "human_sections" / f"{h}.json"
    assert json.loads(b.read_text(encoding="utf-8"))["sections"][0]["end"] == 10.0
    b2 = tq.PRETUNE_DIR / h / "users" / "u1" / "chords" / f"{h}.json"
    assert json.loads(b2.read_text(encoding="utf-8"))["chords"][0]["time"] == 20.0
    assert bad.read_text(encoding="utf-8") == "{not json"   # failed file left as-is


def _scan_env(tmp_path, tracks, analyses, log=None):
    log = [] if log is None else log
    _setup(None, tracks, analyses, log, tmp_path / "scan.json")
    tq._run_fix = lambda rec: log.append(("fix", rec.path))
    return log


def test_excluded_dir_helper():
    assert tq.is_excluded("@1/Ambient Sounds/Rain/x.flac")
    assert tq.is_excluded("@2\\ambient sounds\\x.flac")          # Explorer paths, any case
    assert tq.is_excluded("@1/Relax/Ambient Sounds/Sub/x.flac")      # any depth
    assert not tq.is_excluded("@1/Relax/Ambient Sounds Vol 2/x.flac")  # whole component only
    assert not tq.is_excluded("@1/Jazz/Ambient Sounds.flac")           # a file name is not a folder
    assert not tq.is_excluded("@1/POP/x.flac")


def test_scan_never_touches_excluded_folder(tmp_path):
    tracks = [{"path": "@1/Ambient Sounds/Rain/r.flac"}, {"path": "@1/POP/a.flac"}]
    analyses = {t["path"]: {"fixable": True, "reason": "stable_offset", "offset_cents": 20}
                for t in tracks}
    log = _scan_env(tmp_path, tracks, analyses)
    rec = tq._Record(id="x1", kind="scan", path="@1/", autofix=True)
    tq._run_scan(rec)
    assert [e for e in log if e[0] == "analyze"] == [("analyze", "@1/POP/a.flac")]
    assert [e for e in log if e[0] == "fix"] == [("fix", "@1/POP/a.flac")]
    assert rec.excluded == 1 and rec.total == 1 and rec.result["excluded"] == 1


def test_fix_job_refuses_excluded_folder():
    rec = tq._Record(id="x2", kind="fix", path="@1/Ambient Sounds/Rain/r.flac")
    _REAL_RUN_FIX(rec)    # must return before touching any file / pool
    assert rec.status == tq.SKIPPED and rec.result["reason"] == "excluded_folder"


def test_old_fixable_rows_are_remeasured_but_old_in_tune_rows_reused(tmp_path):
    import json
    import time
    root = tmp_path / "lib"
    root.mkdir()
    names = ["fixable", "quarter", "intune", "v2fixable"]
    old_at = time.time() - 1000
    for n in names:
        (root / f"{n}.flac").write_bytes(b"x")
        os.utime(root / f"{n}.flac", (old_at - 500, old_at - 500))
    report = tmp_path / "scan.json"
    report.write_text(json.dumps({"prefix": "@1/", "partial": True, "at": int(old_at), "rows": [
        {"path": "@1/fixable.flac", "offset_cents": 17, "fixable": True, "reason": "stable_offset"},
        {"path": "@1/quarter.flac", "offset_cents": 48, "fixable": False,
         "reason": "ambiguous_quarter_tone"},
        {"path": "@1/intune.flac", "offset_cents": 2, "fixable": False, "reason": "in_tune"},
        {"path": "@1/v2fixable.flac", "offset_cents": 17, "fixable": True,
         "reason": "stable_offset", "analysis_version": 2},
    ]}), encoding="utf-8")
    tracks = [{"path": f"@1/{n}.flac"} for n in names]
    analyzed = []
    sys.modules["config"] = types.SimpleNamespace(
        resolve_path=lambda p: str(root / p.split("/", 1)[1]))
    sys.modules["data_cache"] = types.SimpleNamespace(get_library_tracks=lambda: tracks)
    tq.SCAN_REPORT = report
    tq._get_pool = lambda: _InlinePool([])
    tq._sub_analyze = lambda full: (analyzed.append(os.path.basename(full)),
                                    {"fixable": False, "reason": "no_stable_pitch",
                                     "offset_cents": 0, "analysis_version": 2})[1]
    rec = tq._Record(id="x3", kind="scan", path="@1/")
    tq._run_scan(rec)
    # fixable / quarter-tone rows predate the stable-pitch gate -> measured again
    assert sorted(analyzed) == ["fixable.flac", "quarter.flac"]
    rows = {r["path"]: r for r in json.loads(report.read_text(encoding="utf-8"))["rows"]}
    assert rows["@1/fixable.flac"]["reason"] == "no_stable_pitch"
    assert rows["@1/intune.flac"]["reason"] == "in_tune"           # reused
    assert rows["@1/v2fixable.flac"]["fixable"] is True            # current version: reused
    assert rows["@1/intune.flac"]["analyzed_at"] == int(old_at)    # keeps its own time


def test_report_keeps_previous_rows_not_rescanned(tmp_path):
    import json
    report = tmp_path / "scan.json"
    report.write_text(json.dumps({"prefix": "@1/", "partial": True, "at": 1000, "rows": [
        {"path": "@1/POP/old.flac", "offset_cents": 5, "reason": "in_tune", "fixable": False},
        {"path": "@1/Ambient Sounds/Rain/r.flac", "offset_cents": 30, "reason": "stable_offset",
         "fixable": True},
        {"path": "@2/Jazz/other.flac", "offset_cents": 9, "reason": "in_tune", "fixable": False},
    ]}), encoding="utf-8")
    tracks = [{"path": "@2/Jazz/new.flac"}]
    analyses = {"@2/Jazz/new.flac": {"fixable": False, "reason": "in_tune", "offset_cents": 1}}
    log = []
    _setup(None, tracks, analyses, log, report)
    rec = tq._Record(id="x4", kind="scan", path="@2/")
    tq._run_scan(rec)
    rep = json.loads(report.read_text(encoding="utf-8"))
    by = {r["path"]: r for r in rep["rows"]}
    assert set(by) == {"@1/POP/old.flac", "@1/Ambient Sounds/Rain/r.flac",
                       "@2/Jazz/other.flac", "@2/Jazz/new.flac"}      # nothing thrown away
    assert rep["scanned"] == 1 and rep["carried"] == 3
    amb = by["@1/Ambient Sounds/Rain/r.flac"]
    assert amb["excluded"] is True and amb["fixable"] is False         # kept, but cannot be batch-fixed
    assert amb["offset_cents"] == 30                                   # old measurement untouched
    assert by["@2/Jazz/new.flac"]["analyzed_at"] > 0
    # the pre-change report was copied aside once
    assert (tmp_path / "scan.before-v2.json").is_file()


def test_cancel_stops_scan_keeps_rows_and_never_cuts_a_fix(tmp_path):
    import json
    tracks = [{"path": f"@1/c{i}.flac"} for i in range(40)]
    analyses = {t["path"]: {"fixable": True, "reason": "stable_offset", "offset_cents": 12}
                for t in tracks}
    log = []
    _setup(None, tracks, analyses, log, tmp_path / "scan.json")
    rec = tq._Record(id="x5", kind="scan", path="@1/", autofix=True, status=tq.RUNNING)

    def fix_then_cancel(r):
        log.append(("fix", r.path))
        if len([e for e in log if e[0] == "fix"]) == 5:
            tq._jobs[rec.id] = rec
            tq.cancel_scans(rec.id)       # cancel arrives while the 5th fix is running

    tq._run_fix = fix_then_cancel
    tq._run_scan(rec)
    fixes = [e for e in log if e[0] == "fix"]
    assert len(fixes) == 5                   # the in-flight fix finished, no sixth started
    assert rec.status == tq.CANCELLED and rec.result["cancelled"] is True
    rep = json.loads((tmp_path / "scan.json").read_text(encoding="utf-8"))
    assert rep["partial"] is True and rep["cancelled"] is True and rep["scanned"] == 5
    assert len([r for r in rep["rows"] if r.get("corrected")]) == 5


def test_cancel_queued_scan_and_worker_skips_it():
    tq._jobs.clear()
    a = tq._Record(id="q1", kind="scan", path="@1/")
    b = tq._Record(id="q2", kind="fix", path="@1/x.flac")
    tq._jobs.update({"q1": a, "q2": b})
    res = tq.cancel_scans()
    assert res == {"cancelled": ["q1"], "stopping": []}
    assert a.status == tq.CANCELLED and b.status == tq.QUEUED     # fix jobs untouched
    assert tq.cancel_scans() == {"cancelled": [], "stopping": []}  # nothing left to cancel
    tq._jobs.clear()


def test_cancel_running_scan_only_flags_it():
    tq._jobs.clear()
    r = tq._Record(id="q3", kind="scan", path="@1/", status=tq.RUNNING)
    tq._jobs["q3"] = r
    assert tq.cancel_scans("q3") == {"cancelled": [], "stopping": ["q3"]}
    assert r.cancel_requested is True and r.status == tq.RUNNING
    tq._jobs.clear()


# ---- stable-pitch gate (needs numpy + librosa; skipped where they are missing) ----

def _signals():
    import numpy as np
    from scipy import signal as ss
    sr, n = 22050, 22050 * 30
    rng = np.random.default_rng(0)
    t = np.arange(n) / sr

    def music(cents=0.0):
        y = np.zeros(n)
        chords = [[48, 52, 55], [53, 57, 60], [55, 59, 62], [48, 52, 55]]
        for i in range(30):
            s, m_len = i * sr, int(1.2 * sr)
            tt = np.arange(m_len) / sr
            for m in chords[(i // 2) % 4]:
                f0 = 440 * 2 ** ((m - 69) / 12 + cents / 1200)
                w = sum((1 / k) * np.sin(2 * np.pi * f0 * k * tt) for k in range(1, 7)) * np.exp(-2.5 * tt)
                y[s:s + m_len] += w[:min(m_len, n - s)]
        return y / np.abs(y).max()

    white = rng.standard_normal(n)
    b, a = ss.butter(4, [300 / (sr / 2), 5000 / (sr / 2)], "band")
    water = ss.lfilter(b, a, white) * (1 + 0.5 * np.sin(2 * np.pi * 0.3 * t))
    b, a = ss.butter(2, 1500 / (sr / 2))
    ocean = ss.lfilter(b, a, rng.standard_normal(n)) * (1 + np.sin(2 * np.pi * 0.1 * t))
    f = np.arange(n // 2 + 1); f[0] = 1
    pink = np.fft.irfft(np.fft.rfft(white) / np.sqrt(f), n)
    brown = np.cumsum(rng.standard_normal(n))
    return sr, music(), {"white": white, "pink": pink, "brown": brown, "water": water, "ocean": ocean}


def test_tonal_fraction_separates_music_from_noise():
    import pytest
    pytest.importorskip("librosa")
    from ai import tuning_detect as td
    sr, music, noises = _signals()
    assert td.tonal_fraction(music, sr) >= 0.7
    for name, y in noises.items():
        assert td.tonal_fraction(y, sr) < td.MIN_TONAL_FRAC / 5, name
    assert td.tonal_fraction(music * 0.0, sr) == 0.0     # silence


def _write_wav(path, y, sr):
    import soundfile as sf
    sf.write(str(path), (y * 0.5).astype("float32"), sr)


def test_analyze_tuning_end_to_end(tmp_path):
    import pytest
    pytest.importorskip("librosa")
    pytest.importorskip("soundfile")
    from ai import tuning_detect as td
    sr, music, noises = _signals()
    # a sharp-by-30-cents recording is still found fixable ...
    import numpy as np
    music = np.tile(music, 4)                    # 120 s: MIN_WINDOWS 30 s windows
    sharp = np.zeros_like(music)
    f = 2 ** (30 / 1200)
    idx = np.arange(len(music)) * f
    sharp = np.interp(idx, np.arange(len(music)), music, right=0.0)
    _write_wav(tmp_path / "sharp.wav", sharp, sr)
    out = td.analyze_tuning(str(tmp_path / "sharp.wav"))
    assert out["analysis_version"] == td.ANALYSIS_VERSION
    assert out["tonal_windows"] >= td.MIN_WINDOWS and out["reason"] != "no_stable_pitch"
    assert out["reason"] == "stable_offset" and 20 <= out["offset_cents"] <= 40, out
    # ... while noise-like material is never fixable, whatever offset librosa invents for it
    for name in ("white", "water", "ocean"):
        y = np.tile(noises[name], 4)
        _write_wav(tmp_path / f"{name}.wav", y / np.abs(y).max(), sr)
        o = td.analyze_tuning(str(tmp_path / f"{name}.wav"))
        assert o["fixable"] is False and o["reason"] == "no_stable_pitch", (name, o)
        assert o["tonal_windows"] == 0


def test_cancel_endpoint_registered():
    src = open(os.path.join(BACKEND, "tuning_api.py"), encoding="utf-8").read()
    assert '@router.post("/scan/cancel")' in src
    assert "tq.cancel_scans(req.id)" in src


if __name__ == "__main__":
    import inspect
    import pathlib
    import tempfile
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            args = [pathlib.Path(tempfile.mkdtemp())] if inspect.signature(fn).parameters else []
            fn(*args)
            print("PASS", name)
