/* live-engine.js — LiveChord 即時和弦引擎 (Phase 1 prototype)
 * 輸入：最近 N 個 PCM 樣本（Float32，預設 16384）。輸出：目前和弦 / 級數 / 調性 / 下一和弦預測。
 * 純 JS、無 DOM 相依，可在 node 下測試：node tools/test_live_engine.js
 */
(function (root) {
  'use strict';

  var SHARP = ['C', 'C♯', 'D', 'D♯', 'E', 'F', 'F♯', 'G', 'G♯', 'A', 'A♯', 'B'];
  var FLAT = ['C', 'D♭', 'D', 'E♭', 'E', 'F', 'G♭', 'G', 'A♭', 'A', 'B♭', 'B'];
  var FLAT_SCALES = { 5: 1, 10: 1, 3: 1, 8: 1, 1: 1, 6: 1 };
  var MAJ_ROMAN = ['I', '♭II', 'II', '♭III', 'III', 'IV', '♯IV', 'V', '♭VI', 'VI', '♭VII', 'VII'];
  var MIN_ROMAN = ['i', '♭ii', 'ii', '♭iii', 'iii', 'iv', '♯iv', 'v', '♭vi', 'vi', '♭vii', 'vii'];
  var DIATONIC = { 0: 'maj', 2: 'min', 4: 'min', 5: 'maj', 7: 'maj', 9: 'min', 11: 'dim' };
  var CHROMATIC = { '3:maj': 1, '8:maj': 1, '10:maj': 1, '5:min': 1, '2:maj': 1, '4:maj': 1, '9:maj': 1 };
  var TPL_IV = { maj: [0, 4, 7], min: [0, 3, 7], dim: [0, 3, 6] };
  var TPL_W = [1.0, 0.9, 0.85, 0.8];
  /* 七和弦（opts.sevenths，MIDI 模式用；音訊模式維持三和弦）。BASE_Q = 對應的三和弦，用於級數、順階判斷與預測 */
  var TPL_7 = { '7': [0, 4, 7, 10], maj7: [0, 4, 7, 11], m7: [0, 3, 7, 10], m7b5: [0, 3, 6, 10], dim7: [0, 3, 6, 9] };
  var BASE_Q = { maj: 'maj', min: 'min', dim: 'dim', '7': 'maj', maj7: 'maj', m7: 'min', m7b5: 'dim', dim7: 'dim' };
  var SUFFIX = { maj: '', min: 'm', dim: 'dim', '7': '7', maj7: 'maj7', m7: 'm7', m7b5: 'm7b5', dim7: 'dim7' };
  /* 七音要「真的有」才選七和弦：旋律頂音權重減半的七音不足以勝過三和弦 */
  var SEVENTH_PENALTY = 0.03;
  var KS_MAJ = [6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88];
  var KS_MIN = [6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17];

  /* 常見和弦進行傾向（相對大調音階的級數 → 下一個和弦權重）。初版先驗，之後混入本曲實際觀察到的轉移。 */
  var STATIC_NEXT = {
    'I': { 'IV': .30, 'V': .25, 'vi': .25, 'ii': .10, 'iii': .05, '♭VII': .05 },
    'ii': { 'V': .55, 'IV': .15, 'I': .10, 'vi': .10, 'iii': .05, 'vii°': .05 },
    'iii': { 'vi': .40, 'IV': .30, 'ii': .15, 'I': .10, 'V': .05 },
    'IV': { 'V': .30, 'I': .30, 'ii': .15, 'vi': .10, '♭VII': .05, 'iv': .05, 'iii': .05 },
    'V': { 'I': .45, 'vi': .30, 'IV': .15, 'iii': .10 },
    'vi': { 'IV': .35, 'ii': .25, 'V': .20, 'iii': .10, 'I': .10 },
    'vii°': { 'I': .60, 'iii': .30, 'vi': .10 },
    '♭VII': { 'I': .45, 'IV': .35, '♭VI': .10, 'V': .10 },
    '♭III': { 'IV': .40, '♭VI': .30, '♭VII': .30 },
    '♭VI': { '♭VII': .50, 'V': .30, 'I': .20 },
    'iv': { 'I': .40, 'V': .40, '♭VII': .20 },
    'II': { 'V': .80, 'ii': .20 },
    'III': { 'vi': .80, 'IV': .20 },
    'VI': { 'ii': .80, 'V': .20 }
  };

  function FFT(n) {
    this.n = n;
    this.cos = new Float32Array(n / 2);
    this.sin = new Float32Array(n / 2);
    for (var i = 0; i < n / 2; i++) {
      this.cos[i] = Math.cos(2 * Math.PI * i / n);
      this.sin[i] = Math.sin(2 * Math.PI * i / n);
    }
    this.rev = new Uint32Array(n);
    var bits = Math.round(Math.log2(n));
    for (var j = 0; j < n; j++) {
      var r = 0;
      for (var b = 0; b < bits; b++) r |= ((j >>> b) & 1) << (bits - 1 - b);
      this.rev[j] = r;
    }
  }
  FFT.prototype.transform = function (re, im) {
    var n = this.n, rev = this.rev, cos = this.cos, sin = this.sin, i, j, t;
    for (i = 0; i < n; i++) {
      j = rev[i];
      if (j > i) {
        t = re[i]; re[i] = re[j]; re[j] = t;
        t = im[i]; im[i] = im[j]; im[j] = t;
      }
    }
    for (var size = 2; size <= n; size *= 2) {
      var half = size / 2, step = n / size;
      for (i = 0; i < n; i += size) {
        for (j = i, k = 0; j < i + half; j++, k += step) {
          var l = j + half;
          var tre = re[l] * cos[k] + im[l] * sin[k];
          var tim = -re[l] * sin[k] + im[l] * cos[k];
          re[l] = re[j] - tre; im[l] = im[j] - tim;
          re[j] += tre; im[j] += tim;
        }
      }
    }
    var k;
  };

  function noteName(pc, flats) { return (flats ? FLAT : SHARP)[((pc % 12) + 12) % 12]; }

  function romanOf(deg, q) {
    if (q === 'maj') return MAJ_ROMAN[deg];
    if (q === 'min') return MIN_ROMAN[deg];
    return MIN_ROMAN[deg] + '°';
  }

  function makeTemplates() {
    var out = {};
    var all = {}, q0;
    for (q0 in TPL_IV) all[q0] = TPL_IV[q0];
    for (q0 in TPL_7) all[q0] = TPL_7[q0];
    Object.keys(all).forEach(function (q) {
      for (var r = 0; r < 12; r++) {
        var v = new Float32Array(12), s = 0;
        all[q].forEach(function (iv, i) { v[(r + iv) % 12] = TPL_W[i]; });
        for (var i = 0; i < 12; i++) s += v[i] * v[i];
        s = Math.sqrt(s);
        for (i = 0; i < 12; i++) v[i] /= s;
        out[r + ':' + q] = v;
      }
    });
    return out;
  }
  var TEMPLATES = makeTemplates();

  function pearson(a, b) {
    var n = 12, ma = 0, mb = 0, i;
    for (i = 0; i < n; i++) { ma += a[i]; mb += b[i]; }
    ma /= n; mb /= n;
    var num = 0, da = 0, db = 0;
    for (i = 0; i < n; i++) {
      num += (a[i] - ma) * (b[i] - mb);
      da += (a[i] - ma) * (a[i] - ma);
      db += (b[i] - mb) * (b[i] - mb);
    }
    return da > 0 && db > 0 ? num / Math.sqrt(da * db) : 0;
  }

  function LiveChordEngine(opts) {
    opts = opts || {};
    this.sr = opts.sampleRate || 48000;
    this.N = opts.fftSize || 16384;
    this.hop = opts.hopSec || 0.125;
    this.silenceRms = opts.silenceRms || 0.002;
    this.margin = opts.margin != null ? opts.margin : 0.04;
    this.confirmFrames = opts.confirmFrames || 2;
    var N = this.N;
    this.fft = new FFT(N);
    this.win = new Float32Array(N);
    for (var i = 0; i < N; i++) this.win[i] = 0.5 - 0.5 * Math.cos(2 * Math.PI * i / (N - 1));
    this.re = new Float32Array(N);
    this.im = new Float32Array(N);
    this.mag = new Float32Array(N / 2);
    this.binHz = this.sr / N;
    this.alphaChroma = Math.exp(-this.hop / (opts.chromaTau || 0.8));
    this.alphaBass = Math.exp(-this.hop / (opts.bassTau || 0.6));
    this.keyDecay = Math.pow(0.5, this.hop / (opts.keyHalfLife || 40));
    this.silenceResetFrames = Math.ceil((opts.silenceResetSec || 4.0) / this.hop); // 長時間無聲 = 歌曲結束/換曲 → 完全重置
    this.softGapFrames = Math.ceil((opts.softGapSec || 0.3) / this.hop);            // 短暫空檔（樂句間、換曲銜接）→ 只清 chroma，保留目前和弦顯示
    this.warmFrames = opts.warmFrames || 3;
    this.sevenths = !!opts.sevenths;
    this.reset();
  }

  LiveChordEngine.prototype.reset = function () {
    this.chroma = new Float32Array(12);
    this.bass = new Float32Array(12);
    this.keyAcc = new Float32Array(12);
    this.keyFrames = 0;
    this.lock = null;
    this.autoKey = { tonic: 0, mode: 'major', conf: 0 };
    this.cur = null;
    this.pending = null;
    this.history = [];
    this.trans = {};
    this.t = 0;
    this.silent = true;
    this.rms = 0;
    this.silentFrames = 0;
    this.warm = 0;
    this.fig = null; this.blockSeen = -1e9; this.invBass = -1;
  };

  /** 換曲：清掉這首歌的所有狀態（保留使用者鎖定的調性）。持續無聲 ≥ silenceResetSec 時自動呼叫，也可手動呼叫。 */
  LiveChordEngine.prototype.resetSong = function () {
    this.chroma.fill(0); this.bass.fill(0); this.keyAcc.fill(0);
    this.keyFrames = 0;
    this.autoKey = { tonic: 0, mode: 'major', conf: 0 };
    this.cur = null; this.pending = null; this.history = []; this.trans = {};
    this.warm = 0;
  };

  /** lock = { tonic:0-11, mode:'major'|'minor' } 或 null（自動） */
  LiveChordEngine.prototype.setKey = function (lock) {
    this.lock = lock ? { tonic: ((lock.tonic % 12) + 12) % 12, mode: lock.mode === 'minor' ? 'minor' : 'major' } : null;
    this.cur = null; this.pending = null;
  };

  LiveChordEngine.prototype._scaleRoot = function () {
    var k = this.lock || this.autoKey;
    return k.mode === 'minor' ? (k.tonic + 3) % 12 : k.tonic;
  };

  LiveChordEngine.prototype._updateKey = function (src) {
    var c = src || this.chroma, i, mx = 0;
    for (i = 0; i < 12; i++) if (c[i] > mx) mx = c[i];
    if (mx > 0) for (i = 0; i < 12; i++) this.keyAcc[i] = this.keyAcc[i] * this.keyDecay + c[i] / mx;
    this.keyFrames++;
    var best = null, bestOther = -2, scores = [];
    for (var t = 0; t < 12; t++) {
      var rmaj = new Array(12), rmin = new Array(12);
      for (i = 0; i < 12; i++) { rmaj[i] = KS_MAJ[(i - t + 12) % 12]; rmin[i] = KS_MIN[(i - t + 12) % 12]; }
      scores.push({ tonic: t, mode: 'major', r: pearson(this.keyAcc, rmaj) });
      scores.push({ tonic: t, mode: 'minor', r: pearson(this.keyAcc, rmin) });
    }
    scores.sort(function (a, b) { return b.r - a.r; });
    best = scores[0];
    var bestScale = best.mode === 'minor' ? (best.tonic + 3) % 12 : best.tonic;
    for (i = 1; i < scores.length; i++) {
      var s = scores[i], sr = s.mode === 'minor' ? (s.tonic + 3) % 12 : s.tonic;
      if (sr !== bestScale) { bestOther = s.r; break; }
    }
    this.autoKey = { tonic: best.tonic, mode: best.mode, conf: Math.max(0, best.r - bestOther) };
  };

  LiveChordEngine.prototype._analyze = function (x) {
    var N = this.N, half = N / 2, re = this.re, im = this.im, win = this.win, mag = this.mag, i;
    for (i = 0; i < N; i++) { re[i] = x[i] * win[i]; im[i] = 0; }
    this.fft.transform(re, im);
    var scale = 4 / N; // Hann 視窗：弦波峰值 = A*N/4
    for (i = 0; i < half; i++) mag[i] = Math.sqrt(re[i] * re[i] + im[i] * im[i]) * scale;
    var cur = new Float32Array(12), bas = new Float32Array(12);
    var kLo = Math.max(2, Math.floor(45 / this.binHz)), kHi = Math.min(half - 2, Math.floor(2200 / this.binHz));
    for (var k = kLo; k <= kHi; k++) {
      var m = mag[k];
      if (m <= mag[k - 1] || m < mag[k + 1]) continue;
      var a = Math.log(mag[k - 1] + 1e-9), b = Math.log(m + 1e-9), c = Math.log(mag[k + 1] + 1e-9);
      var den = a - 2 * b + c, d = den < 0 ? 0.5 * (a - c) / den : 0;
      var f = (k + d) * this.binHz;
      var pitch = 69 + 12 * Math.log2(f / 440), r = Math.round(pitch);
      var pc = ((r % 12) + 12) % 12;
      var w = Math.max(0, 1 - Math.abs(pitch - r) * 1.5);
      var v = Math.log1p(m * 200) * w;
      if (f >= 80) cur[pc] += v;
      if (f <= 230) bas[pc] += v;
    }
    return { chroma: cur, bass: bas };
  };

  function normMax(v) {
    var mx = 0, i;
    for (i = 0; i < 12; i++) if (v[i] > mx) mx = v[i];
    if (mx > 0) for (i = 0; i < 12; i++) v[i] /= mx;
    return v;
  }

  LiveChordEngine.prototype.processFrame = function (x) {
    var N = this.N, s = 0, i;
    for (i = 0; i < N; i++) s += x[i] * x[i];
    this.rms = Math.sqrt(s / N);
    this.t += this.hop;
    if (this.rms < this.silenceRms) {
      this.silent = true;
      this.silentFrames++;
      if (this.silentFrames === this.softGapFrames) { this.chroma.fill(0); this.bass.fill(0); this.warm = 0; } // 不碰 cur：畫面不會閃「偵測中」
      if (this.silentFrames === this.silenceResetFrames) this.resetSong();
      return this.state();
    }
    this.silent = false;
    this.silentFrames = 0;
    this.warm++;
    var an = this._analyze(x), c = normMax(an.chroma), b = normMax(an.bass);
    var ac = this.alphaChroma, ab = this.alphaBass;
    for (i = 0; i < 12; i++) {
      this.chroma[i] = ac * this.chroma[i] + (1 - ac) * c[i];
      this.bass[i] = ab * this.bass[i] + (1 - ab) * b[i];
    }
    this._updateKey();
    this._decide();
    return this.state();
  };

  /** MIDI 輸入：chordNotes = 和弦手（分割點以下）目前按住的 MIDI 音高，melodyNotes = 旋律手的音（只參與調性判斷）。
   *  音名是確定的，不做平滑；和弦手少於 2 個不同音名時沿用目前和弦（放開琴鍵或單音經過音不換和弦）。
   *  建議用 { confirmFrames: 1, margin: 0, warmFrames: 0 } 建立引擎，按下即換。 */
  LiveChordEngine.prototype.processNotes = function (chordNotes, melodyNotes, t) {
    var pcs = new Float32Array(12), mel = new Float32Array(12), lowest = -1;
    (chordNotes || []).forEach(function (m) { pcs[m % 12] = 1; if (lowest < 0 || m < lowest) lowest = m; });
    (melodyNotes || []).forEach(function (m) { mel[m % 12] = 1; });
    return this.processWeighted(pcs, lowest < 0 ? -1 : lowest % 12, mel, t);
  };

  /** 加權版：chroma[12] = 各音名權重（0-1），bassPc = 低音音名（-1 = 無），melody[12] = 只參與調性的音。
   *  權重 ≥ 0.3 的音名少於 2 個時沿用目前和弦。 */
  LiveChordEngine.prototype.processWeighted = function (chroma, bassPc, melody, t, timing) {
    var keyC = new Float32Array(12), n = 0, any = false, i;
    if (t != null) this.t = t;
    this.silent = false;
    for (i = 0; i < 12; i++) {
      if (chroma[i] >= 0.3) n++;
      keyC[i] = Math.max(chroma[i], melody ? melody[i] * 0.5 : 0);
      if (keyC[i] > 0) any = true;
    }
    if (!any) { this.fig = null; return this.state(); }
    this._updateKey(keyC);
    if (n < 2) return this.state();
    this.chroma = Float32Array.from(chroma);
    this.timing = timing || null;   /* { onset[12], bassOnset }：NoteMemory 提供，七和弦進入判斷用 */
    this.bass = new Float32Array(12); if (bassPc >= 0) this.bass[bassPc] = 1;
    this.warm = Math.max(this.warm, this.warmFrames);
    this._decide();
    this._updateInv();
    return this.state();
  };

  /** 全鍵盤和弦記憶（類似編曲琴的 AI 全鍵盤和弦辨識），純邏輯、時間由呼叫者給（秒）。
   *  - 按住的音權重 1；放開後依 tau 秒指數衰減 → 分解和弦、Alberti、左手琶音也湊得成和弦
   *  - 延音踏板踩著時放開的音照算「還在響」，但衰減慢一倍（換和弦沒放踏板時舊音會自然退場）
   *  - 很短的音（< 0.12 s，多半是經過音／裝飾音）權重減半
   *  - 同時有 ≥ 3 個音名、且最高音比次高音高出五度以上（≥ 8 半音，跟和弦分開）時，最高音當旋律，權重 × 0.5；
   *    和弦內的音程（轉位、密集排列，最多到四／五度，例如 G3 B3 E4 = Em/G、B3 D4 F4）不算旋律，
   *    否則頂端的和弦音被減半：G3 B3 E4 會判成 G、頂端的七音會被吃掉
   *    被判成旋律的音放開後仍是旋律（否則右手 2 放開、再彈 3 時，淡出中的 2 會以全權重把 Cmaj7 拉成 G）
   *  - 低音 = 權重 ≥ 0.4、非旋律的最低音（不能只看按著的鍵：Alberti 每一刻按著的可能是上方的音；
   *    也不能讓低音淡出得更慢：上一個和弦較低的 bass 會壓過新和弦的 bass，G7 → C 會被判成 G7 / Em）
   *  - onset[pc] = 該音名最近一次按下的時間，bassOnset = 低音那個音按下的時間
   *  - 同時按下 ≥ 3 個鍵（60 ms 內）= 新的和弦手勢：在它之前按下、已放開（含踏板延音）的音視為舊和聲，
   *    權重 × 0.3 且不能當低音（左手 Cmaj7 換到 Am7 時，剛放開的 G3 比新的 A3 低，不能讓它當 bass）。
   *    Alberti／分解和弦一次只按一個鍵，不會觸發
   *  - split < 128 時，split 以上的音只參與調性（只看左手模式） */
  function NoteMemory(opts) {
    opts = opts || {};
    this.tau = opts.tau || 0.5;
    this.notes = {};      /* midi → { on, off, pedal } */
    this.pedalDown = false;
    this.blockAt = -1e9;
  }
  NoteMemory.prototype.noteOn = function (m, t) {
    this.notes[m] = { on: t, off: null, pedal: false };
    var first = t, cnt = 0;
    for (var k in this.notes) {
      var n = this.notes[k];
      if (n.off === null && !n.pedal && t - n.on <= 0.06) { cnt++; if (n.on < first) first = n.on; }
    }
    if (cnt >= 3) this.blockAt = first;
  };
  NoteMemory.prototype.noteOff = function (m, t) {
    var n = this.notes[m];
    if (!n || n.off !== null) return;
    if (this.pedalDown) n.pedal = true; else n.off = t;
    n.dur = t - n.on;
  };
  NoteMemory.prototype.pedal = function (down, t) {
    this.pedalDown = down;
    if (down) return;
    for (var m in this.notes) { var n = this.notes[m]; if (n.pedal) { n.pedal = false; n.off = t; } }
  };
  NoteMemory.prototype._w = function (n, t) {
    var w, tau = this.tau;
    if (n.pedal) w = Math.exp(-(t - n.on - (n.dur || 0)) / (tau * 2));
    else if (n.off === null) return 1;
    else w = Math.exp(-(t - n.off) / tau);
    return n.dur < 0.12 ? w * 0.5 : w;
  };
  /** 回傳 { chroma[12], melody[12], bassPc, held:[midi], active:[midi] }，並清掉衰減到 < 0.1 的音 */
  NoteMemory.prototype.weights = function (t, split) {
    var chroma = new Float32Array(12), melody = new Float32Array(12), list = [], held = [], m, i;
    split = split || 128;
    for (m in this.notes) {
      var n = this.notes[m], w = this._w(n, t);
      if (w < 0.1) { delete this.notes[m]; continue; }
      if (n.off === null && !n.pedal) held.push(+m);
      var stale = (n.off !== null || n.pedal) && n.on < this.blockAt;
      list.push({ m: +m, w: stale ? w * 0.3 : w, on: n.on, n: n, stale: stale });
    }
    list.sort(function (a, b) { return a.m - b.m; });
    var chordList = list.filter(function (e) { return e.m < split; });
    list.forEach(function (e) { if (e.m >= split) melody[e.m % 12] = Math.max(melody[e.m % 12], e.w); });
    chordList.forEach(function (e) { if (e.n.melody) e.w *= 0.5; });
    var pcSet = {};
    chordList.forEach(function (e) { if (e.w >= 0.3) pcSet[e.m % 12] = 1; });
    if (Object.keys(pcSet).length >= 3 && chordList.length >= 2) {
      var top = chordList[chordList.length - 1], below = chordList[chordList.length - 2];
      if (!top.n.melody && top.m - below.m >= 8) { top.n.melody = true; top.w *= 0.5; }
    }
    var bassPc = -1, bassOnset = 0, bassMidi = -1, onset = [];
    for (i = 0; i < 12; i++) onset.push(-1e9);
    /* 選低音時不扣短音的一半：斷奏的分解和弦每個音都短，根音若被當經過音，第一個和弦會先閃成上方音的和弦 */
    for (i = 0; i < chordList.length; i++) if (chordList[i].w * (chordList[i].n.dur < 0.12 ? 2 : 1) >= 0.4 && !chordList[i].n.melody && !chordList[i].stale) { bassMidi = chordList[i].m; bassPc = bassMidi % 12; bassOnset = chordList[i].on; break; }
    chordList.forEach(function (e) { onset[e.m % 12] = Math.max(onset[e.m % 12], e.on); });
    chordList.forEach(function (e) { var pc = e.m % 12; chroma[pc] = Math.max(chroma[pc], e.w); });
    return { chroma: chroma, melody: melody, bassPc: bassPc, held: held, onset: onset, bassOnset: bassOnset,
      bassMidi: bassMidi, blockAt: this.blockAt,
      notes: chordList.map(function (e) { return { m: e.m, w: e.w, on: e.on, held: e.n.off === null && !e.n.pedal, melody: !!e.n.melody }; }),
      active: list.map(function (e) { return e.m; }) };
  };
  LiveChordEngine.NoteMemory = NoteMemory;

  LiveChordEngine.prototype._candidates = function (scaleRoot) {
    var out = [];
    for (var r = 0; r < 12; r++) {
      ['maj', 'min'].forEach(function (q) { out.push({ root: r, q: q }); });
    }
    out.push({ root: (scaleRoot + 11) % 12, q: 'dim' });
    if (this.sevenths) {
      for (var r7 = 0; r7 < 12; r7++) Object.keys(TPL_7).forEach(function (q) { out.push({ root: r7, q: q }); });
    }
    return out.map(function (c) {
      var deg = (c.root - scaleRoot + 12) % 12, bq = BASE_Q[c.q];
      var dia = DIATONIC[deg] === bq;
      c.deg = deg; c.diatonic = dia;
      c.prior = dia ? 0.06 : (CHROMATIC[deg + ':' + bq] ? 0.02 : 0);
      if (bq !== c.q) c.prior -= SEVENTH_PENALTY;
      c.id = c.root + ':' + c.q;
      return c;
    });
  };

  /* 七和弦的進出規則（只在 sevenths 開啟時）：
     - 要「變成」七和弦，七音必須是現在彈的（權重 ≥ 0.85）；上一個和弦正在淡出的音不算
       （否則 C → F 時淡出的 E 會讓 F 先閃成 Fmaj7）
     - 已經是七和弦時，七音還在響（≥ 0.3）就維持，不退回同根三和弦（Alberti 每 4 個音才彈一次七音，不閃爍） */
  LiveChordEngine.prototype._eligible7 = function (c) {
    var cur = this.cur, sev = TPL_7[c.q];
    if (sev) {
      var pc7 = (c.root + sev[3]) % 12, w7 = this.chroma[pc7], tm = this.timing;
      if (cur && cur.id === c.id) return w7 >= 0.3;
      /* 七音要在低音之後（或同時）彈下：C → Am 時，A 之前剛彈的 G 屬於 C，不能讓 Am 變 Am7 */
      return w7 >= 0.85 && (!tm || tm.onset[pc7] >= tm.bassOnset - 0.05);
    }
    if (cur && cur.root === c.root && TPL_7[cur.q] && BASE_Q[cur.q] === c.q) {
      return this.chroma[(c.root + TPL_7[cur.q][3]) % 12] < 0.3;
    }
    return true;
  };

  /* 目前和弦的每個和弦音都還「按著」（實際按住的鍵，踏板延音不算）時，和聲沒有變：上面加的音是旋律或延伸音，
     只允許換成同根和弦（C → Cmaj7 可以，Cmaj7 → G 不行）。例：左手按住 5-7-1-3（Cmaj7），右手彈 2 不會跳成 G。 */
  LiveChordEngine.prototype._heldLockRoot = function () {
    var cur = this.cur, tm = this.timing;
    if (!cur || !tm || !tm.held || !tm.held.length) return null;
    var hp = {}, ivs = TPL_IV[cur.q] || TPL_7[cur.q];
    tm.held.forEach(function (m) { hp[m % 12] = 1; });
    for (var i = 0; i < ivs.length; i++) if (!hp[(cur.root + ivs[i]) % 12]) return null;
    return cur.root;
  };

  /* 分解和弦鎖：左手彈分解和弦／Alberti 時，低音放開後淡出，剩下的上方音會被判成別的和弦
     （C-G-E-G 的 C 淡掉 → E G = Em、低音變 G；Am 的 C E → C；G 的 B D → Bdim），伴奏 bass 跟著跳。
     所以只要正在響的音（權重 ≥ 0.3）全是目前和弦的和弦音，就只允許同根和弦（C ↔ Cmaj7 照常）。
     以下情況解除，照常重新判斷：
     - 這個和弦開始後彈下了和弦外的音（換和弦、加七音都會先出現新的音），而且之後又彈了一個音或已過 0.25 秒
     - 新彈下的低音比這個和弦開始時的低音還低、且不同音名（Cmaj7 → 低音 E 的 Em）
     - 整個和弦一起按下（區塊手勢，NoteMemory.blockAt）：同時按下的音本身就是可靠的新和弦
     - 所有音都停了（記憶清空），或這個和弦的低音那個鍵已經 3 秒不在記憶中：停頓後重新開始，不沿用舊和弦
       （慢速琶音的根音可能 2–3 秒才再彈一次，太短會在中途解鎖） */
  var FIGURE_LOCK_SEC = 3;
  LiveChordEngine.prototype._figureLockRoot = function () {
    var cur = this.cur, tm = this.timing, fig = this.fig;
    this.figBreak = null;
    if (!cur || !tm || !tm.notes) return null;
    if (tm.blockAt > this.blockSeen) { this.blockSeen = tm.blockAt; return null; }
    if (!fig || fig.bass < 0) return null;
    if (tm.active && tm.active.indexOf(fig.bass) >= 0) fig.seen = this.t;
    if (this.t - fig.seen > FIGURE_LOCK_SEC) return null;
    /* 低音（根音）每隔多久重彈一次：超過 1.5 個週期沒再彈，表示換成別的音型了（Cmaj7 → 同音區的 E G B = Em，
       E G B 全是 Cmaj7 的和弦音，不解鎖會一直停在 Cmaj7） */
    var i, e;
    for (i = 0; i < tm.notes.length; i++) {
      e = tm.notes[i];
      if (e.m === fig.bass && e.on > fig.lastOn + 0.01) { fig.period = e.on - fig.lastOn; fig.lastOn = e.on; }
    }
    if (fig.period && this.t - fig.lastOn > 1.5 * fig.period + 0.1) return null;
    if (tm.bassMidi >= 0 && tm.bassMidi < fig.bass && tm.bassOnset > fig.t && tm.bassPc !== cur.root) return null;
    var ivs = TPL_7[cur.q] || TPL_IV[cur.q], inChord = {};
    for (i = 0; i < ivs.length; i++) inChord[(cur.root + ivs[i]) % 12] = 1;
    /* 和弦外的音：不算上一個和弦還在淡出的音（這個和弦開始前彈的，否則 C → Am 時淡出的 G 會把 Am 拉回 C），
       也不算右手旋律音（旋律的經過音不是換和弦） */
    var first = Infinity, low = Infinity;
    for (i = 0; i < tm.notes.length; i++) {
      e = tm.notes[i];
      if (e.w >= 0.3 && !e.melody && !inChord[e.m % 12] && e.on >= fig.t - 0.05) { first = Math.min(first, e.on); low = Math.min(low, e.m); }
    }
    if (first === Infinity) return cur.root;
    /* 只有一個新音時先等一下：換和弦的第一個音（F → G 的 G2）跟淡出中的 F A C 會湊成 Am7，
       等第二個音（D3）或 0.25 秒再判，才不會閃過一個錯的和弦 */
    var since = 0;
    for (i = 0; i < tm.notes.length; i++) if (!tm.notes[i].melody && tm.notes[i].on >= first - 0.03) since++;
    if (since < 2 && this.t - first < 0.25) return cur.root;
    this.figBreak = first; this.breakLow = low;
    return null;
  };
  /* 換和弦（分解和弦鎖因新音解除）且新的音在低音區（比這個和弦的低音高不到八度）時，
     換和弦前彈過、已放開的音是上一個和弦：權重 × 0.3、不能當低音，跟區塊手勢的舊音一樣。
     否則 F → G 的 G2 D3 會和淡出的 F A 湊成 Dm。和弦外的新音都在高音區時不觸發，維持原本判法 */
  LiveChordEngine.prototype._demoteBeforeBreak = function () {
    var tm = this.timing, first = this.figBreak, fig = this.fig;
    this.breakBass = null;
    if (first == null || !tm.notes || !fig) return;
    var i, e;
    if (!(this.breakLow < fig.bass + 12)) return;
    var chroma = new Float32Array(12), bassPc = -1;
    for (i = 0; i < tm.notes.length; i++) {
      e = tm.notes[i];
      var old = !e.held && e.on < first - 0.03, w = old ? e.w * 0.3 : e.w;
      chroma[e.m % 12] = Math.max(chroma[e.m % 12], w);
      if (bassPc < 0 && !old && !e.melody) { bassPc = e.m % 12; this.breakBass = e.m; }   /* 換和弦後彈下的最低音就是新低音（斷奏的短音權重低，也不能漏掉） */
    }
    this.chroma = chroma;
    this.bass = new Float32Array(12); if (bassPc >= 0) this.bass[bassPc] = 1;
  };
  var INV_GAP = 7;   /* 低音跟上面的音隔幾個半音以上才算「單獨彈的低音」（完全五度） */
  /* 轉位低音：這個和弦開始時彈的最低音是和弦音、但不是根音（C/E 的 E），而且是「單獨彈的低音」
     ——上方已經有至少兩個別的音名、全都隔五度以上（左手 E2 + 右手 C4 E4 G4）→ 伴奏 bass 改彈它。
     左手為了聲部進行彈的密集轉位（E2 G2 C3、G3 B3 C4 E4、分解的 E2 C3 G2 C3）最低音不是刻意的低音，bass 照彈根音
     （使用者回報：那種情況 bass 彈最低音聽起來不和諧）。預設根音、確認後才改彈低音；這個和弦期間一出現
     離低音不到五度的音就不再當轉位（分解和弦的第 2 個音還沒出現時，無法分辨）。
     低音用和弦開始時的那個音、不用「現在最低的音」：分解和弦的根音放開淡出後，最低的會變成上方的音。
     低音是和弦外的音（經過音）時照彈根音。停頓（記憶清空）不清掉：同一個和弦停一下再彈，bass 不會從 E 跳回 C */
  LiveChordEngine.prototype._updateInv = function () {
    var cur = this.cur, fig = this.fig, tm = this.timing;
    if (!cur || !fig || !tm || !tm.notes || fig.bass < 0) return;
    var bass = fig.bass, pc = bass % 12, ivs = TPL_7[cur.q] || TPL_IV[cur.q], pcs = {}, n = 0;
    tm.notes.forEach(function (e) {
      if (e.melody || e.m <= bass || e.m % 12 === pc || e.on < fig.t - 0.05 && !e.held) return;
      if (e.m - bass < INV_GAP) fig.noInv = true;
      if (!pcs[e.m % 12]) { pcs[e.m % 12] = 1; n++; }
    });
    var tone = false;
    for (var i = 0; i < ivs.length; i++) if ((cur.root + ivs[i]) % 12 === pc) tone = true;
    this.invBass = tone && pc !== cur.root && !fig.noInv && n >= 2 ? pc : -1;
  };
  LiveChordEngine.prototype._setFigure = function () {
    var tm = this.timing;
    if (!tm || !tm.notes) { this.fig = null; return; }
    var bass = this.figBreak != null && this.breakBass != null ? this.breakBass : tm.bassMidi, on = this.t;
    tm.notes.forEach(function (e) { if (e.m === bass) on = e.on; });
    this.fig = { bass: bass, t: this.t, seen: this.t, lastOn: on, period: 0 };
    this.invBass = -1;
    this._updateInv();
  };

  LiveChordEngine.prototype._decide = function () {
    if (this.warm < this.warmFrames) return; // 剛開始/換曲後先累積幾幀 chroma，避免第一幀亂判
    var scaleRoot = this._scaleRoot(), cands = this._candidates(scaleRoot);
    var lockRoot = this._heldLockRoot(), figRoot = this._figureLockRoot();
    if (lockRoot === null) lockRoot = figRoot;
    if (figRoot === null) this._demoteBeforeBreak();
    var cn = new Float32Array(12), sum = 0, i;
    for (i = 0; i < 12; i++) sum += this.chroma[i] * this.chroma[i];
    sum = Math.sqrt(sum) || 1;
    for (i = 0; i < 12; i++) cn[i] = this.chroma[i] / sum;
    var bn = normMax(Float32Array.from(this.bass));
    var best = null, curScore = -9;
    for (var ci = 0; ci < cands.length; ci++) {
      var cd = cands[ci], tpl = TEMPLATES[cd.id], dot = 0;
      if (lockRoot !== null && cd.root !== lockRoot) continue;
      if (this.sevenths && !this._eligible7(cd)) continue;
      for (i = 0; i < 12; i++) dot += cn[i] * tpl[i];
      cd.score = dot + 0.22 * bn[cd.root] + cd.prior;
      if (!best || cd.score > best.score) best = cd;
      if (this.cur && cd.id === this.cur.id) curScore = cd.score;
    }
    if (!this.cur) { this._switchTo(best, scaleRoot); return; }
    if (best.id === this.cur.id) {
      this.pending = null; this.cur = this._fill(best, scaleRoot);
      if (figRoot === null) this._setFigure();   /* 沒上鎖時重新判斷仍是同一和弦（例如重新按一次）：以這次的低音為準 */
      return;
    }
    if (best.score > curScore + this.margin) {
      if (this.pending && this.pending.id === best.id) this.pending.n++;
      else this.pending = { id: best.id, n: 1 };
      if (this.pending.n >= this.confirmFrames) this._switchTo(best, scaleRoot);
    } else {
      this.pending = null;
      // 當前和弦仍在，但調性可能改變：刷新級數
      for (ci = 0; ci < cands.length; ci++) if (cands[ci].id === this.cur.id) this.cur = this._fill(cands[ci], scaleRoot);
    }
  };

  LiveChordEngine.prototype._fill = function (c, scaleRoot) {
    var roman0 = romanOf(c.deg, BASE_Q[c.q]);
    var flats = !!FLAT_SCALES[scaleRoot] || roman0.indexOf('♭') >= 0;
    var bassPc = 0, mx = -1;
    for (var i = 0; i < 12; i++) if (this.bass[i] > mx) { mx = this.bass[i]; bassPc = i; }
    return {
      id: c.id, root: c.root, q: c.q, deg: c.deg, diatonic: c.diatonic,
      name: noteName(c.root, flats) + SUFFIX[c.q],
      rootName: noteName(c.root, flats),
      roman: roman0,   /* 三和弦層級的級數（輪盤位置、預測表用）；七和弦的完整級數由 chord-function.js 依和弦名算 */
      bassName: noteName(bassPc, flats),
      score: c.score
    };
  };

  LiveChordEngine.prototype._switchTo = function (c, scaleRoot) {
    var nc = this._fill(c, scaleRoot), prev = this.cur;
    if (prev) {
      var m = this.trans[prev.roman] || (this.trans[prev.roman] = {});
      m[nc.roman] = (m[nc.roman] || 0) + 1;
    }
    this.cur = nc; this.pending = null; this.invBass = -1;
    this._setFigure();
    this.history.push({ t: this.t, roman: nc.roman, name: nc.name });
    if (this.history.length > 24) this.history.shift();
  };

  /** 下一和弦預測：靜態先驗 × 3 + 本曲觀察到的轉移次數 */
  LiveChordEngine.prototype.predict = function (roman, topN) {
    var prior = STATIC_NEXT[roman] || {}, obs = this.trans[roman] || {}, K = 3, p = {}, tot = 0, key;
    for (key in prior) { p[key] = (p[key] || 0) + prior[key] * K; }
    for (key in obs) { p[key] = (p[key] || 0) + obs[key]; }
    for (key in p) tot += p[key];
    var arr = [];
    for (key in p) arr.push({ roman: key, p: tot ? p[key] / tot : 0 });
    arr.sort(function (a, b) { return b.p - a.p; });
    return arr.filter(function (e) { return e.p >= 0.08; }).slice(0, topN || 3);
  };

  LiveChordEngine.prototype.romanToChord = function (roman) {
    var scaleRoot = this._scaleRoot(), flats = !!FLAT_SCALES[scaleRoot];
    for (var q in TPL_IV) {
      for (var deg = 0; deg < 12; deg++) {
        if (romanOf(deg, q) === roman) {
          var root = (scaleRoot + deg) % 12;
          flats = flats || roman.indexOf('♭') >= 0;
          return { roman: roman, deg: deg, q: q, diatonic: DIATONIC[deg] === q,
            name: noteName(root, flats) + (q === 'min' ? 'm' : q === 'dim' ? 'dim' : '') };
        }
      }
    }
    return null;
  };

  LiveChordEngine.prototype.state = function () {
    var scaleRoot = this._scaleRoot(), flats = !!FLAT_SCALES[scaleRoot];
    var k = this.lock || this.autoKey;
    var next = [];
    if (this.cur && !this.silent) {
      var self = this;
      next = this.predict(this.cur.roman, 3).map(function (e) {
        var c = self.romanToChord(e.roman) || { name: e.roman, diatonic: false };
        return { roman: e.roman, name: c.name, p: e.p, diatonic: c.diatonic };
      });
    }
    return {
      silent: this.silent, rms: this.rms, t: this.t,
      key: { tonic: k.tonic, mode: k.mode, name: noteName(k.tonic, flats) + (k.mode === 'minor' ? ' minor' : ' major'),
        scaleRoot: scaleRoot, auto: !this.lock, conf: this.autoKey.conf, flats: flats },
      chord: this.cur, pending: this.pending, next: next,
      invBass: this.cur ? this.invBass : -1,   /* 轉位低音音名（-1 = 原位，bass 彈根音） */
      chroma: Array.prototype.slice.call(this.chroma), history: this.history.slice()
    };
  };

  LiveChordEngine.noteName = noteName;
  LiveChordEngine.FFT = FFT;
  LiveChordEngine.DIATONIC = DIATONIC;

  if (typeof module !== 'undefined' && module.exports) module.exports = LiveChordEngine;
  else root.LiveChordEngine = LiveChordEngine;
})(typeof window !== 'undefined' ? window : this);
