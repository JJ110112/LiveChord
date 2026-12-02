/** 樂譜渲染模組 — VexFlow grand-staff + 播放光帶座標.
 *
 * Caller owns three sibling elements inside #scoreLayer:
 *   <div id="scoreStage"></div>   ← we render VexFlow SVG inside here
 *   #scoreChordRow                ← caller paints chord-symbol spans
 *   #scoreCursor                  ← caller moves the cursor via timeToX()
 *
 * The Stage container is exclusively ours: we clear+rebuild on every render().
 * Lazy init — init() is only called the first time both gates evaluate true:
 *   - body.score-eligible (waterfall wrapper ≥ ~540 px AND non-overview)
 *   - localStorage.livechord_show_score === "true"
 *
 * destroy() is called when either gate flips off, so portrait phones and
 * collapsed states don't keep eating VexFlow memory.
 */

/* global Vex */

(function (global) {
  "use strict";

  // VexFlow 4.x UMD bundle exposes Vex.Flow.* (same namespace as 3.x).
  function _VF() {
    return (global.Vex && global.Vex.Flow) ? global.Vex.Flow : null;
  }

  // ------- Pitch helpers -------

  const _FLAT_KEYS = new Set(["F", "Bb", "Eb", "Ab", "Db", "Gb", "Cb"]);
  const _PC_TO_NAME_SHARP = ["c", "c#", "d", "d#", "e", "f", "f#", "g", "g#", "a", "a#", "b"];
  const _PC_TO_NAME_FLAT  = ["c", "db", "d", "eb", "e", "f", "gb", "g", "ab", "a", "bb", "b"];

  function _midiToVexKey(midi, key) {
    const pc = ((midi % 12) + 12) % 12;
    const oct = Math.floor(midi / 12) - 1; // MIDI 60 = C4 → "c/4"
    const tonic = String(key || "C").replace(/m$/i, "");
    const table = _FLAT_KEYS.has(tonic) ? _PC_TO_NAME_FLAT : _PC_TO_NAME_SHARP;
    return table[pc] + "/" + oct;
  }

  // ------- Duration / meter helpers -------
  // Internal beat math uses quarter-note equivalents. VexFlow receives the
  // actual meter denominator (e.g. 6/8 => Voice({ num_beats: 6, beat_value: 8 }))
  // while durations are decomposed into readable plain/dotted notes.

  const _EPS = 1e-6;
  const _DUR_BEATS = { w: 4, h: 2, q: 1, "8": 0.5, "16": 0.25, "32": 0.125 };
  const _DUR_TIERS = [
    ["w", 4],
    ["hd", 3],
    ["h", 2],
    ["qd", 1.5],
    ["q", 1],
    ["8d", 0.75],
    ["8", 0.5],
    ["16d", 0.375],
    ["16", 0.25],
    ["32", 0.125],
  ];

  function _parseTimeSig(timeSig) {
    const m = String(timeSig || "4/4").replace(/\s+/g, "").match(/^(\d+)\/(\d+)$/);
    const numerator = m ? Math.max(1, parseInt(m[1], 10) || 4) : 4;
    const denominator = m ? Math.max(1, parseInt(m[2], 10) || 4) : 4;
    return {
      numerator,
      denominator,
      quarterBeats: numerator * (4 / denominator),
    };
  }

  function _durToBeats(d) {
    const s = String(d || "");
    const base = s.replace(/r/g, "").replace(/\./g, "").replace(/d/g, "");
    let b = _DUR_BEATS[base] || 0;
    if (s.indexOf(".") >= 0 || s.indexOf("d") >= 0) b *= 1.5;
    return b;
  }

  function _quantizeBeats(secs, quarterSecs) {
    return Math.max(0.125, Math.round((secs / Math.max(0.001, quarterSecs)) * 8) / 8);
  }

  function _beatsToDurations(beats) {
    const out = [];
    let remain = Math.max(0, Math.round(beats * 8) / 8);
    for (const [dur, b] of _DUR_TIERS) {
      while (remain >= b - _EPS) {
        out.push({ dur, beats: b });
        remain -= b;
        remain = Math.round(remain * 1000) / 1000;
      }
    }
    if (out.length === 0 && beats > _EPS) out.push({ dur: "32", beats: 0.125 });
    return out;
  }

  function _beatsToRests(beats, makeRest) {
    const out = [];
    for (const spec of _beatsToDurations(beats)) out.push(makeRest(spec));
    return out;
  }

  function _eventTime(e) {
    const t = Number(e && (e.time != null ? e.time : e.start));
    return Number.isFinite(t) ? t : 0;
  }

  function _eventDuration(e, fallback) {
    const d = Number(e && e.duration);
    if (Number.isFinite(d) && d > 0) return d;
    const start = Number(e && (e.time != null ? e.time : e.start));
    const end = Number(e && e.end);
    if (Number.isFinite(start) && Number.isFinite(end) && end > start) return end - start;
    return fallback;
  }

  // VexFlow 4 reads the dot count from "hd" / "qd" / "8d" but does NOT draw
  // the dot: without the Dot modifier a dotted half reads as a plain half
  // followed by an unexplained gap.
  function _attachDots(sn, spec) {
    const VF = _VF();
    if (!VF || !/d$/.test(String(spec && spec.dur || ""))) return;
    try {
      if (VF.Dot && VF.Dot.buildAndAttach) VF.Dot.buildAndAttach([sn], { all: true });
      else if (sn.addDotToAll) sn.addDotToAll();
    } catch (_) {}
  }

  // ------- ScoreRender public API -------

  const ScoreRender = {
    _host: null,        // the stage <div>; VexFlow renders <svg> inside this
    _renderer: null,
    _context: null,
    _barLayout: null,
    _rangeStart: 0,
    _rangeEnd: 0,
    _ready: false,

    /** Lazy init. `stageEl` is an empty <div> we own end-to-end. */
    init(stageEl, { width, height }) {
      const VF = _VF();
      if (!VF || !stageEl) return false;
      this.destroy();
      this._host = stageEl;
      this._host.innerHTML = "";
      try {
        this._renderer = new VF.Renderer(this._host, VF.Renderer.Backends.SVG);
        this._renderer.resize(Math.max(200, width | 0), Math.max(80, height | 0));
        this._context = this._renderer.getContext();
      } catch (e) {
        console.warn("[score-render] init failed", e);
        return false;
      }
      this._ready = true;
      return true;
    },

    /** Render a single window of measures. */
    render(opts) {
      const VF = _VF();
      if (!VF || !this._ready || !this._host) return;
      this._opts = opts || {};
      const { timeSig = "4/4", key = "C", bpm = 120, timeRange, barLines = [], lhNotes = [], rhNotes = [] } = this._opts;

      // Recreate renderer + svg from scratch each render — VexFlow doesn't
      // expose a "clear" primitive and our pages re-flow on every page turn.
      this._host.innerHTML = "";
      const width = this._host.clientWidth || 600;
      const height = this._host.clientHeight || 160;
      try {
        this._renderer = new VF.Renderer(this._host, VF.Renderer.Backends.SVG);
        this._renderer.resize(width, height);
        this._context = this._renderer.getContext();
      } catch (e) {
        console.warn("[score-render] renderer rebuild failed", e);
        return;
      }
      const ctx = this._context;

      const meter = _parseTimeSig(timeSig);
      const quarterSecs = 60 / Math.max(40, bpm);
      const fallbackBarSecs = meter.quarterBeats * quarterSecs;

      const range = timeRange || { start: 0, end: 4 * fallbackBarSecs };
      const barWindows = this._barWindows(range, barLines, fallbackBarSecs);
      const numBars = barWindows.length;

      // leftPad needs to clear the treble clef's flourish (it extends ~6 px
      // to the left of the staff line); rightPad keeps the last bar's notes
      // from butting up against the pedal-sustain indicator below the
      // waterfall edge — and absorbs VexFlow Formatter's natural-width
      // overshoot on dense eighth/sixteenth bars (stems + flags can stick
      // ~12 px past the last notehead).
      const leftPad = 18;
      const rightPad = 40;
      // First bar carries clef + key signature + time signature. Real width
      // depends on the key (D major = 2 sharps, A♭ = 4 flats etc), but
      // ~96 px covers typical pop keys without squeezing bar 1's music area
      // noticeably narrower than bar 2+ (which has only ~5 px left padding).
      const firstBarExtra = 96;
      const totalUsable = Math.max(200, width - leftPad - rightPad);
      const restBarW = Math.max(60, (totalUsable - firstBarExtra) / numBars);

      // CRITICAL: VexFlow's Stave(x, y, w) treats `y` as the TOP of the
      // stave's *visual box* (which includes 40 px above-staff headroom for
      // high ledger notes), NOT the top staff line itself. The bottom staff
      // line sits at y + 80, and ledger notes BELOW (D2, C2, B1, A1) extend
      // further. Measured y offsets from stave.y for the bass clef:
      //   G2 (bottom line)        → +80
      //   E2 (1st ledger below)   → +90
      //   D2                      → +95
      //   C2 (2nd ledger below)   → +100   ← + 12 px more for ♯/♭ glyph
      //   A1 (3rd ledger below)   → +110   ← + 12 px more for ♯/♭ glyph
      // Sharps/flats are centered vertically on the notehead but extend
      // ~12 px above AND below it (the glyph is ~25 px tall). So an
      // accidental on C2 reaches stave.y + 112; on A1, stave.y + 122.
      // Reserved bottom = 135 to fit C#2 / Cb2 / A#1 / Ab1 with margin.
      const topY = 4;
      const bottomY = Math.max(94, height - 135);

      const trebleStaves = [];
      const bassStaves = [];

      let x = leftPad;
      this._barLayout = [];
      for (let i = 0; i < numBars; i++) {
        const w = (i === 0 ? firstBarExtra : 0) + restBarW;
        const treble = new VF.Stave(x, topY, w);
        const bass = new VF.Stave(x, bottomY, w);
        if (i === 0) {
          try {
            treble.addClef("treble").addKeySignature(key).addTimeSignature(timeSig);
            bass.addClef("bass").addKeySignature(key).addTimeSignature(timeSig);
          } catch (_) { /* ignore bad key */ }
        }
        try {
          treble.setContext(ctx).draw();
          bass.setContext(ctx).draw();
        } catch (e) { console.warn("[score-render] stave draw", e); }
        trebleStaves.push(treble);
        bassStaves.push(bass);
        // xStart MUST be the start of the music area, NOT stave.getX(). For
        // bar 1 that's after clef + key + time (~64–100 px past getX()); for
        // bar 2+ it's ~5 px past getX(). Without this, cursor at t=tStart
        // sits BEFORE the first notehead — looks like score lags playback.
        const musicStartX = (typeof treble.getNoteStartX === "function")
          ? treble.getNoteStartX() : x;
        this._barLayout.push({
          xStart: musicStartX,
          xEnd: x + w,
          tStart: barWindows[i].start,
          tEnd: barWindows[i].end,
        });
        x += w;
      }

      // Brace + left line on the first bar — grand-staff visual cue.
      try {
        new VF.StaveConnector(trebleStaves[0], bassStaves[0])
          .setType(VF.StaveConnector.type.BRACE).setContext(ctx).draw();
        new VF.StaveConnector(trebleStaves[0], bassStaves[0])
          .setType(VF.StaveConnector.type.SINGLE_LEFT).setContext(ctx).draw();
      } catch (_) {}

      // A short first / last bar on the page is a pickup or a cut-off end
      // bar (sheet-music MIDI writes the pickup as its own 2/4). Notating it
      // as a full meter window stretched its 16ths into 8ths; instead it is
      // notated at the page's typical bar length — a pickup ends on its bar
      // line with leading rests, a short end bar gets trailing rests.
      const lens = barWindows.map(w => w.end - w.start).sort((a, b) => a - b);
      const typicalBar = lens.length > 1 ? lens[Math.floor(lens.length / 2)] : fallbackBarSecs;
      const within = (evs, s, e) => (evs || []).filter(ev => {
        const t = _eventTime(ev);
        return t < e - 0.001 && t + _eventDuration(ev, 0) > s + 0.001;
      });

      // Notes — per bar Voice with Padding Patch
      this._pendingTies = {};
      for (let i = 0; i < numBars; i++) {
        let barStart = barWindows[i].start;
        let barEnd = barWindows[i].end;
        let rhSrc = rhNotes, lhSrc = lhNotes;
        const short = (barEnd - barStart) < 0.9 * typicalBar;
        if (short && (i === 0 || i === numBars - 1) && numBars > 1) {
          rhSrc = within(rhNotes, barStart, barEnd);
          lhSrc = within(lhNotes, barStart, barEnd);
          if (i === 0) barStart = barEnd - typicalBar;
          else barEnd = barStart + typicalBar;
          // Cursor follows the same window the notes were placed in.
          this._barLayout[i].tStart = barStart;
          this._barLayout[i].tEnd = barEnd;
        }
        const localQuarterSecs = Math.max(0.001, (barEnd - barStart) / meter.quarterBeats);
        const rhVexNotes = this._buildBarNotesV2(rhSrc, barStart, barEnd, localQuarterSecs, meter, key, "treble");
        const lhVexNotes = this._buildBarNotesV2(lhSrc, barStart, barEnd, localQuarterSecs, meter, key, "bass");
        this._drawVoice(rhVexNotes, trebleStaves[i], meter);
        this._drawVoice(lhVexNotes, bassStaves[i], meter);
      }
      this._pendingTies = {};

      this._rangeStart = range.start;
      this._rangeEnd = range.end;
    },

    _barWindows(range, barLines, fallbackBarSecs) {
      const start = Number(range && range.start) || 0;
      const end = Number(range && range.end) || (start + fallbackBarSecs);
      const points = [start, end];
      for (const line of barLines || []) {
        const t = Number(line);
        if (Number.isFinite(t) && t > start + 0.01 && t < end - 0.01) points.push(t);
      }
      points.sort((a, b) => a - b);
      const unique = [];
      for (const p of points) {
        if (!unique.length || Math.abs(p - unique[unique.length - 1]) > 0.01) unique.push(p);
      }
      // Use explicit downbeats only when at least one usable bar line sits
      // inside the current page. Empty downbeats must fall back to the
      // uniform meter grid instead of turning the whole page into one bar.
      if (unique.length > 2) {
        const windows = [];
        for (let i = 0; i < unique.length - 1; i++) {
          if (unique[i + 1] > unique[i] + 0.05) windows.push({ start: unique[i], end: unique[i + 1] });
        }
        if (windows.length) return windows;
      }

      const rangeSecs = Math.max(0.001, end - start);
      const numBars = Math.max(1, Math.round(rangeSecs / Math.max(0.001, fallbackBarSecs)));
      const barSecs = rangeSecs / numBars;
      const windows = [];
      for (let i = 0; i < numBars; i++) {
        windows.push({ start: start + i * barSecs, end: start + (i + 1) * barSecs });
      }
      return windows;
    },

    _buildBarNotesV2(events, barStart, barEnd, quarterSecs, meter, key, clef) {
      const VF = _VF();
      const pitchMin = clef === "bass" ? 33 : 53;
      const pitchMax = clef === "bass" ? 72 : 100;
      const fallbackDur = quarterSecs * 0.5;
      const inBar = [];
      for (const e of events || []) {
        const t = _eventTime(e);
        const p = Number(e && (e.pitch != null ? e.pitch : e.midi));
        if (!Number.isFinite(p) || p < pitchMin || p > pitchMax) continue;
        const dur = _eventDuration(e, fallbackDur);
        const end = t + dur;
        if (end <= barStart + 0.001 || t >= barEnd - 0.001) continue;
        inBar.push({
          time: Math.max(t, barStart),
          sourceTime: t,
          end,
          pitch: Math.round(p),
          finger: Number(e.finger) >= 1 && Number(e.finger) <= 5 ? Number(e.finger) : null,
          crossesIn: t < barStart - 0.001,
          crossesOut: end > barEnd + 0.001,
        });
      }
      inBar.sort((a, b) => a.time - b.time || a.pitch - b.pitch);

      const makeRest = (spec) => {
        const sn = new VF.StaveNote({
          keys: clef === "treble" ? ["b/4"] : ["d/3"],
          duration: spec.dur + "r",
          clef,
        });
        sn._lcBeats = spec.beats;
        _attachDots(sn, spec);
        return sn;
      };

      const makeNote = (keys, spec, tieIn, tieOut, midis, time, fingers) => {
        const sn = new VF.StaveNote({ keys, duration: spec.dur, clef });
        sn._lcBeats = spec.beats;
        sn._lcDur = spec.dur;
        _attachDots(sn, spec);
        sn._lcMidis = midis || [];
        sn._lcFingers = fingers || [];
        sn._lcClef = clef;
        sn._lcTime = time;
        sn._lcTieIn = tieIn || [];
        sn._lcTieOut = tieOut || [];
        keys.forEach((k, idx) => {
          const c = k.charAt(1);
          if (c === "#" || c === "b") {
            try { sn.addModifier(new VF.Accidental(c), idx); } catch (_) {}
          }
        });
        return sn;
      };

      const notes = [];
      let prevEnd = barStart;
      // Humanized accompaniment often leaves 10-30 ms overlaps/gaps between
      // adjacent notes. Those are performance details, not readable rests; if
      // we quantize them literally the voice can overfill to 4.125+ beats and
      // VexFlow falls back to an all-rest bar.
      const minVisualGap = Math.max(0.03, quarterSecs * 0.125);
      let cursor = 0;
      while (cursor < inBar.length) {
        const t0 = inBar[cursor].time;
        const group = [];
        while (cursor < inBar.length && Math.abs(inBar[cursor].time - t0) < 0.03) {
          group.push(inBar[cursor]);
          cursor++;
        }
        const noteEndT = Math.min(barEnd, Math.max(...group.map(e => e.end)));
        if (noteEndT <= prevEnd + minVisualGap) {
          // Fully absorbed by the previous notated duration.
          continue;
        }
        const effectiveStart = Math.max(t0, prevEnd);
        if (t0 > prevEnd + minVisualGap) {
          notes.push(..._beatsToRests(_quantizeBeats(t0 - prevEnd, quarterSecs), makeRest));
          prevEnd = t0;
        }

        const noteBeats = Math.min(
          meter.quarterBeats,
          _quantizeBeats(Math.max(quarterSecs * 0.125, noteEndT - effectiveStart), quarterSecs)
        );
        const pitchSet = new Set();
        const items = [];
        for (const g of group) {
          if (!pitchSet.has(g.pitch)) {
            pitchSet.add(g.pitch);
            items.push(g);
          }
        }
        items.sort((a, b) => a.pitch - b.pitch);
        const keys = items.map(item => _midiToVexKey(item.pitch, key));
        const durSpecs = _beatsToDurations(noteBeats);
        for (let i = 0; i < durSpecs.length; i++) {
          const tieIn = [];
          const tieOut = [];
          items.forEach((item, idx) => {
            const id = `${clef}:${item.pitch}:${item.sourceTime.toFixed(4)}:${item.end.toFixed(4)}`;
            if ((i === 0 && item.crossesIn) || i > 0) tieIn.push({ id, index: idx });
            if ((i === durSpecs.length - 1 && item.crossesOut) || i < durSpecs.length - 1) tieOut.push({ id, index: idx });
          });
          notes.push(keys.length
            ? makeNote(keys, durSpecs[i], tieIn, tieOut, items.map(it => it.pitch), t0, items.map(it => it.finger))
            : makeRest(durSpecs[i]));
        }
        prevEnd = Math.max(prevEnd, t0 + noteBeats * quarterSecs);
      }
      if (prevEnd < barEnd - 0.01) {
        notes.push(..._beatsToRests(_quantizeBeats(barEnd - prevEnd, quarterSecs), makeRest));
      }

      const beatsOf = (n) => Number(n._lcBeats) || _durToBeats(n.getDuration ? n.getDuration() : n.duration);
      let filled = notes.reduce((s, n) => s + beatsOf(n), 0);
      let diff = Math.round((meter.quarterBeats - filled) * 1000) / 1000;
      if (diff > 0.001) {
        notes.push(..._beatsToRests(diff, makeRest));
        filled = notes.reduce((s, n) => s + beatsOf(n), 0);
        diff = Math.round((meter.quarterBeats - filled) * 1000) / 1000;
      }
      if (Math.abs(diff) > 0.001) {
        return _beatsToRests(meter.quarterBeats, makeRest);
      }
      return notes;
    },

    _drawVoice(stavenotes, stave, meter) {
      const VF = _VF();
      if (!stavenotes || !stavenotes.length) return;
      try {
        const voice = new VF.Voice({
          num_beats: meter.numerator,
          beat_value: meter.denominator,
        });
        voice.setStrict(false);
        voice.addTickables(stavenotes);
        // Format width target — pack notes into music area minus 44 px
        // right buffer. The 44 px absorbs:
        //   ~10 px notehead radius
        //   ~12 px sharp/flat accidental glyph next to the rightmost note
        //   ~10 px eighth-note flag
        //   ~12 px breathing space before the bar line
        // Without this, dense eighth/sixteenth bars overflow the bar line
        // (the rightmost notehead + its accidental visually exceed the
        // staff's right edge). VexFlow's Formatter will pack tighter than
        // its "minimum" width if forced, sacrificing visual breathing
        // between notes — preferable to overflow.
        const stEnd = stave.getX() + stave.getWidth();
        const stStart = (typeof stave.getNoteStartX === "function") ? stave.getNoteStartX() : stave.getX();
        const musicW = Math.max(40, stEnd - stStart - 44);
        // Beam eighths/sixteenths per beat (dotted quarter in 6/8, 12/8) so a
        // run of 16ths reads as a group, like a printed score, and drops its
        // flags. Must exist before format() so flags aren't counted into the
        // width. opts.beams === false turns it off.
        let beams = [];
        if (!(this._opts && this._opts.beams === false) && VF.Beam && VF.Beam.generateBeams) {
          try {
            const groups = meter.denominator === 8 && meter.numerator % 3 === 0
              ? [new VF.Fraction(3, 8)] : [new VF.Fraction(1, 4)];
            beams = VF.Beam.generateBeams(stavenotes, { groups });
          } catch (_) { beams = []; }
        }
        new VF.Formatter().joinVoices([voice]).format([voice], musicW);
        voice.draw(this._context, stave);
        beams.forEach(b => { try { b.setContext(this._context).draw(); } catch (_) {} });
        this._drawTiesForNotes(stavenotes);
        if (this._opts && typeof this._opts.jianpu === "function") this._drawJianpu(stavenotes);
        if (this._opts && this._opts.fingering) this._drawFingering(stavenotes, stave);
      } catch (e) {
        console.warn("[score-render] voice draw failed", e);
      }
    },

    /** Piano finger numbers (1-5) for the score export, printed-score style:
     *  right hand in a row ABOVE the treble staff, left hand in a row BELOW
     *  the bass staff. A note whose stem / ledger lines poke past the staff
     *  pushes its number further out so it never sits on the note. Chord
     *  fingers stack in a column, highest note on top. Each digit sits in a
     *  small circle so it can't be read as a jianpu number. Tie
     *  continuations aren't re-labelled; notes without a finger get none. */
    _drawFingering(stavenotes, stave) {
      const svg = this._context && this._context.svg;
      if (!svg || !stave) return;
      const NS = "http://www.w3.org/2000/svg";
      const FONT = Math.max(7, Math.min(16, Number(this._opts.fingeringSize) || 9.5));
      const R = FONT * 0.66;         // circle radius; ys below are circle centres
      const STEP = 2 * R + 1;
      for (const sn of stavenotes || []) {
        const fingers = sn._lcFingers;
        if (!fingers || !fingers.length) continue;
        const tied = new Set((sn._lcTieIn || []).map(t => t.index));
        // midis/fingers are sorted low→high; print high→low (top to bottom).
        const labels = fingers.map((f, i) => (tied.has(i) ? null : f)).filter(f => f).reverse();
        if (!labels.length) continue;
        let x, bb = null;
        try {
          x = (sn.getNoteHeadBeginX() + sn.getNoteHeadEndX()) / 2;
          bb = sn.getBoundingBox();
        } catch (_) { continue; }
        const above = sn._lcClef !== "bass";
        let ys;
        if (above) {
          // Centre of the bottom (lowest-note) circle.
          let base = stave.getYForLine(0) - R - 3;
          if (bb) base = Math.min(base, bb.getY() - R - 2);
          base = Math.max(base, R + 1 + (labels.length - 1) * STEP);
          ys = labels.map((_, k) => base - (labels.length - 1 - k) * STEP);
        } else {
          // Centre of the top (highest-note) circle.
          let top = stave.getYForLine(4) + R + 3;
          if (bb) top = Math.max(top, bb.getY() + bb.getH() + R + 2);
          // Keep the stack inside the sheet for very low chords (C2 + ledgers).
          const H = (this._host && this._host.clientHeight) || 0;
          if (H) top = Math.min(top, H - R - 1 - (labels.length - 1) * STEP);
          ys = labels.map((_, k) => top + k * STEP);
        }
        labels.forEach((f, k) => {
          const c = document.createElementNS(NS, "circle");
          c.setAttribute("cx", x.toFixed(1));
          c.setAttribute("cy", ys[k].toFixed(1));
          c.setAttribute("r", String(R));
          c.setAttribute("class", "lc-fg-ring");
          c.setAttribute("fill", "#fff");
          c.setAttribute("stroke", "#000");
          c.setAttribute("stroke-width", "0.9");
          svg.appendChild(c);
          const t = document.createElementNS(NS, "text");
          t.setAttribute("x", x.toFixed(1));
          t.setAttribute("y", ys[k].toFixed(1));
          t.setAttribute("class", "lc-fg");
          t.setAttribute("text-anchor", "middle");
          t.setAttribute("dominant-baseline", "central");
          t.setAttribute("font-family", "Arial, Helvetica, sans-serif");
          t.setAttribute("font-size", String(FONT));
          t.setAttribute("font-weight", "700");
          t.setAttribute("fill", "#000");
          t.textContent = String(f);
          svg.appendChild(t);
        });
      }
    },

    /** Jianpu digits for the score export. Each digit sits to the RIGHT of
     *  its notehead (after the dot of a dotted note), so the notehead stays
     *  visible and a quarter / half / whole can still be told apart. It gets
     *  a white halo so it reads over staff lines and stems, and a colour so
     *  it can't be mistaken for fingering. Tie continuations aren't
     *  re-labelled.
     *  Size follows the note value: half and longer at the chosen size,
     *  quarter 0.9×, eighth 0.8×, 16th 0.7×, 32nd 0.6× — short notes sit
     *  close together and get smaller digits.
     *  Chord tones closer together than one digit is tall (a triad in 3rds)
     *  stack in a column — highest note on top, one digit-height apart — so
     *  digits never overlap at any size. */
    _drawJianpu(stavenotes) {
      const svg = this._context && this._context.svg;
      if (!svg) return;
      const NS = "http://www.w3.org/2000/svg";
      const BASE = Math.max(8, Math.min(28, Number(this._opts.jianpuSize) || 15));
      const scaleFor = (beats) => (beats >= 2 ? 1 : beats >= 1 ? 0.9 : beats >= 0.5 ? 0.8 : beats >= 0.25 ? 0.7 : 0.6);
      for (const sn of stavenotes || []) {
        const midis = sn._lcMidis;
        if (!midis || !midis.length) continue;
        let ys, x1;
        try {
          ys = sn.getYs();
          x1 = sn.getNoteHeadEndX();
        } catch (_) { continue; }
        const FONT = Math.max(7, BASE * scaleFor(Number(sn._lcBeats) || 1));
        const dotted = /d$/.test(String(sn._lcDur || ""));
        const x = x1 + 2 + (dotted ? FONT * 0.45 : 0);
        const tied = new Set((sn._lcTieIn || []).map(t => t.index));
        // Top to bottom (smaller y = higher pitch).
        const items = midis.map((m, i) => i)
          .filter(i => !tied.has(i))
          .map(i => ({ y: ys[i], label: this._opts.jianpu(midis[i], sn._lcTime) }))
          .filter(it => it.label)
          .sort((a, b) => a.y - b.y);
        if (!items.length) continue;
        const STEP = FONT * 0.95;              // one digit height + a hair of halo
        let crowded = false;
        for (let k = 1; k < items.length; k++) {
          if (items[k].y - items[k - 1].y < STEP) { crowded = true; break; }
        }
        let placed;
        if (crowded) {
          const mid = (items[0].y + items[items.length - 1].y) / 2;
          const top = Math.max(FONT * 0.6, mid - STEP * (items.length - 1) / 2);
          placed = items.map((it, k) => ({ y: top + k * STEP, label: it.label }));
        } else {
          placed = items.map(it => ({ y: it.y, label: it.label }));
        }
        for (const p of placed) {
          const t = document.createElementNS(NS, "text");
          t.setAttribute("x", x.toFixed(1));
          t.setAttribute("y", p.y.toFixed(1));
          t.setAttribute("class", "lc-jp");
          t.setAttribute("text-anchor", "start");
          t.setAttribute("dominant-baseline", "central");
          t.setAttribute("font-family", "Arial, Helvetica, sans-serif");
          t.setAttribute("font-size", FONT.toFixed(1));
          t.setAttribute("font-weight", "700");
          t.setAttribute("fill", "#c62828");
          t.setAttribute("stroke", "#ffffff");
          t.setAttribute("stroke-width", (FONT * 0.28).toFixed(1));
          t.setAttribute("stroke-linejoin", "round");
          t.setAttribute("paint-order", "stroke");
          t.textContent = p.label;
          svg.appendChild(t);
        }
      }
    },

    /** Whole-song sheet for export. Renders each system off-screen with a
     *  private instance (the live #scoreLayer state is untouched) and returns
     *  [{ svg: "<svg viewBox…>", width, height, start, end, labels:[{x,text}] }].
     *  opts: { systems: [[{start,end}, …], …], rhNotes, lhNotes, timeSig, key,
     *          bpm, width, height, jianpu?: (midi, t) => string, fingering?: bool,
     *          chords?: [{time, text}] } */
    renderSheet(opts) {
      const VF = _VF();
      if (!VF) throw new Error("VexFlow not loaded");
      const W = opts.width || 760;
      const H = opts.height || 280;
      const host = document.createElement("div");
      host.style.cssText = "position:absolute;left:-20000px;top:0;width:" + W + "px;height:" + H + "px;overflow:hidden;";
      document.body.appendChild(host);
      const r = Object.create(ScoreRender);
      const out = [];
      try {
        for (const bars of opts.systems || []) {
          if (!bars.length) continue;
          const start = bars[0].start;
          const end = bars[bars.length - 1].end;
          if (!r.init(host, { width: W, height: H })) throw new Error("renderer init failed");
          r.render({
            timeRange: { start, end },
            barLines: bars.map(b => b.start),
            timeSig: opts.timeSig, key: opts.key, bpm: opts.bpm,
            rhNotes: opts.rhNotes, lhNotes: opts.lhNotes, jianpu: opts.jianpu, jianpuSize: opts.jianpuSize, fingering: !!opts.fingering, fingeringSize: opts.fingeringSize, beams: true,
          });
          const svgEl = host.querySelector("svg");
          if (!svgEl) continue;
          svgEl.setAttribute("viewBox", "0 0 " + W + " " + H);
          svgEl.removeAttribute("style");
          const labels = (opts.chords || [])
            .filter(c => c.time >= start - 0.001 && c.time < end - 0.001)
            .map(c => ({ x: r.timeToX(c.time), text: c.text }));
          out.push({ svg: svgEl.outerHTML, width: W, height: H, start, end, labels });
        }
      } finally {
        r.destroy();
        host.remove();
      }
      return out;
    },

    _drawTiesForNotes(stavenotes) {
      const VF = _VF();
      if (!VF || !this._context) return;
      this._pendingTies = this._pendingTies || {};
      for (const sn of stavenotes || []) {
        for (const tie of (sn._lcTieIn || [])) {
          const from = this._pendingTies[tie.id];
          if (!from) continue;
          try {
            new VF.StaveTie({
              first_note: from.note,
              last_note: sn,
              first_indices: [from.index],
              last_indices: [tie.index],
            }).setContext(this._context).draw();
          } catch (e) {
            console.warn("[score-render] tie draw failed", e);
          }
        }
        for (const tie of (sn._lcTieOut || [])) {
          this._pendingTies[tie.id] = { note: sn, index: tie.index };
        }
      }
    },

    /** Hot-path: derive cursor x for currentTime from cached bar layout. */
    timeToX(t) {
      const bl = this._barLayout;
      if (!bl || !bl.length) return 0;
      for (let i = 0; i < bl.length; i++) {
        const b = bl[i];
        if (t >= b.tStart && t < b.tEnd) {
          const frac = (t - b.tStart) / Math.max(0.001, b.tEnd - b.tStart);
          return b.xStart + frac * (b.xEnd - b.xStart);
        }
      }
      if (t < bl[0].tStart) return bl[0].xStart;
      return bl[bl.length - 1].xEnd;
    },

    currentRange() {
      return { start: this._rangeStart || 0, end: this._rangeEnd || 0 };
    },

    /** Drop SVG content + renderer refs so hidden state doesn't keep memory. */
    destroy() {
      if (this._host) {
        try { this._host.innerHTML = ""; } catch (_) {}
      }
      this._host = null;
      this._renderer = null;
      this._context = null;
      this._barLayout = null;
      this._ready = false;
    },
  };

  global.ScoreRender = ScoreRender;
})(window);
