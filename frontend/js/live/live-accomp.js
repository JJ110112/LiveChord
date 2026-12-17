/* live-accomp.js — 即時伴奏（你彈、AI 跟）實驗。純 WebAudio，不用 Tone.js。
 * 每個八分音符讀一次「目前和弦」（getChord 回傳 { root: 0-11, q: 'maj'|'min'|'dim'|七和弦, bass: 轉位低音 0-11 或 -1 } 或 null），
 * 用 lookahead 排程（每 25 ms 排未來 120 ms）。換和弦時 bass 立刻改彈新根音，不等下一拍。
 */
(function (root) {
  'use strict';

  /* 每小節 8 個八分音符。bass：R 根音 / 5 五度 / 8 高八度 / 3 三度 / null 不彈；drum：k 大鼓 s 小鼓 h 腳踏鈸 */
  var STYLES = {
    pop8: { label: '流行 8 Beat', swing: 0,
      bass: ['R', null, 'R', '5', 'R', null, '8', '5'], len: 1,
      drum: ['kh', 'h', 'sh', 'h', 'kh', 'kh', 'sh', 'h'] },
    ballad: { label: '抒情（bass + 輕鼓）', swing: 0,
      bass: ['R', null, null, null, '5', null, null, null], len: 4,
      drum: ['k', 'h', 'h', 'h', 'sh', 'h', 'h', 'h'], drumGain: 0.5 },
    shuffle: { label: 'Shuffle / 藍調', swing: 0.33,
      bass: ['R', '3', '5', '6', '8', '6', '5', '3'], len: 1,
      drum: ['kh', 'h', 'sh', 'h', 'kh', 'h', 'sh', 'kh'] }
  };
  var IV = { R: 0, '3': 4, '5': 7, '6': 9, '8': 12 };

  function LiveAccomp(getChord) {
    this.getChord = getChord;
    this.ctx = null; this.out = null; this.noise = null;
    this.bpm = 100; this.style = 'pop8'; this.volume = 0.7;
    this.running = false; this.armed = false; this.timer = null;
    this.step = 0; this.nextTime = 0; this.voices = []; this.lastChordId = null;
    this.dynRange = 0.6; this.vel = 0.6;   /* 力度動態：範圍（0 = 關）、平滑後的彈奏力度 0-1 */
    this.follow = true; this.beatTimes = []; this.lastOnset = -1; this.onTempo = null;
    this.lastActivity = 0; this.paused = false; this.onPause = null;
    this.midiOut = null; this.sentLog = [];
    this.mix = { bass: 1, drum: 1 };   /* 分軌音量（mixer）：0–1.5，1 = 原本的音量；總音量 volume 另外乘 */
  }

  /* MIDI 輸出（用鍵盤本身的音色彈 bass，例如 AstroLab）：port = Web MIDI 的 MIDIOutput，null = 瀏覽器合成。
     鼓維持瀏覽器合成（鍵盤的音色不一定有鼓組）。
     - 送出時間 = 排程時間 + 瀏覽器輸出延遲：跟瀏覽器的鼓同時被聽到
     - note-on / note-off 都等到開始前 40 ms 內才送（帶時間戳），換和弦時還沒送出的音可以直接取消；
       note-off 不提早送，否則被取消的音留下的 note-off 會切掉下一個同音高的音
     - 力度 = 伴奏音量 × 力度動態
     - AstroLab 會把收到的音（不論頻道）原樣從 USB 傳回電腦；isEcho() 讓介面濾掉，否則 bass 會被當成使用者彈的音 */
  var MIDI_SEND_AHEAD = 0.04, MIDI_CH = 0;
  LiveAccomp.prototype.setMidiOut = function (port) {
    if ((port || null) === this.midiOut) return;   /* 埠狀態事件會重複呼叫：同一個埠不要取消排好的音 */
    var self = this, now = this.ctx ? this.ctx.currentTime : 0;
    this.voices.forEach(function (v) { if (v.midi) self._kill(v, now); });
    this.voices = this.voices.filter(function (v) { return !v.midi; });
    this.midiOut = port || null; this.midiErrShown = false;
  };
  LiveAccomp.prototype._perfAt = function (t) {
    var lat = this.ctx.outputLatency || this.ctx.baseLatency || 0;
    return performance.now() + (t + lat - this.ctx.currentTime) * 1000;
  };
  LiveAccomp.prototype._midiSend = function (bytes, at) {
    try { this.midiOut.send(bytes, at); } catch (e) {
      if (this.onMidiError && !this.midiErrShown) { this.midiErrShown = true; this.onMidiError(e); }   /* 只報一次，不洗版 */
      return;
    }
    var now = performance.now();
    this.sentLog = this.sentLog.filter(function (x) { return x.at > now - 2000; });
    this.sentLog.push({ on: bytes[0] >> 4 === 9 && bytes[2] > 0, note: bytes[1], vel: bytes[2], at: Math.max(at, now) });
  };
  /** 介面收到 MIDI 輸入時先問：是不是我們剛送出、被鍵盤回傳的音（同音高、同力度、時間差 < 150 ms） */
  LiveAccomp.prototype.isEcho = function (d) {
    if (!this.sentLog.length) return false;
    var cmd = d[0] >> 4, on = cmd === 9 && d[2] > 0, now = performance.now();
    if (cmd !== 8 && cmd !== 9) return false;
    return this.sentLog.some(function (x) { return x.on === on && x.note === d[1] && (!on || x.vel === d[2]) && Math.abs(now - x.at) < 150; });
  };
  LiveAccomp.prototype._flushMidi = function () {
    if (!this.midiOut) return;
    var self = this, horizon = this.ctx.currentTime + MIDI_SEND_AHEAD;
    this.voices.forEach(function (v) {
      if (!v.midi) return;
      if (!v.sent && v.t <= horizon) { v.sent = true; self._midiSend([0x90 | MIDI_CH, v.note, v.vel], self._perfAt(v.t)); }
      if (v.sent && !v.offSent && v.t + v.dur <= horizon) { v.offSent = true; self._midiSend([0x80 | MIDI_CH, v.note, 0], self._perfAt(v.t + v.dur)); }
    });
    var now = this.ctx.currentTime;
    this.voices = this.voices.filter(function (v) { return !v.midi || !v.offSent || v.t + v.dur + 0.3 > now; });
  };

  /* 自動暫停（類似編曲琴的 Sync Stop）：放開所有琴鍵、一小節（4 拍）沒有新音 → 伴奏停下並回到待命，
     下一個鍵按下就從第 1 拍重新開始。按住和弦（結尾長音）算還在彈，不會停。
     介面在每個 note-on 及「還有鍵按著」時呼叫 touch()。 */
  var PAUSE_BEATS = 4;
  LiveAccomp.PAUSE_BEATS = PAUSE_BEATS;
  LiveAccomp.prototype.touch = function () { if (this.ctx) this.lastActivity = this.ctx.currentTime; };
  LiveAccomp.prototype._pause = function () {
    if (this.timer) clearInterval(this.timer);
    this.timer = null; this.running = false; this.armed = true; this.paused = true;
    var self = this, now = this.ctx.currentTime;
    this.voices.forEach(function (v) { self._kill(v, now); });
    this.voices = []; this.lastChordId = null;
    if (this.onPause) this.onPause();
  };

  /* 速度跟隨（拍點鎖相，PLL）：使用者的音落在伴奏某一拍附近（± 20% 拍長）時，
     誤差 err = 使用者的音 − 那一拍實際響起的時間（排程時間 + 輸出延遲）。
     - 相位：下一個要排的拍子移 err × 0.5（立刻追上，單次最多 10% 拍長）
     - 速度：拍長 += err × 0.3（收斂到使用者的速度，單次最多 ±4%）
     增益依模擬選定（tools/test_live_accomp.js）：100 → 90 約 8 拍收斂；連續漸慢 100 → 80 時落後約 25 ms
     （0.35 / 0.12 時落後約 60 ms，聽得出來）；人手 ±12 ms 的誤差不會讓速度漂移。
     落在反拍、16 分音符位置的音（離拍子 ≥ 25% 拍長）不採計，旋律節奏不會把速度帶走。
     和弦／分解和弦一次落下的多個音只算第一個（50 ms 內合併）。 */
  var FOLLOW = { window: 0.2, phase: 0.5, period: 0.3, maxShift: 0.1, maxRate: 0.04 };
  LiveAccomp.FOLLOW = FOLLOW;
  LiveAccomp.prototype.setFollow = function (on) { this.follow = !!on; };
  /** 使用者按下一個鍵；t = AudioContext 時間（省略 = 現在） */
  LiveAccomp.prototype.onUserOnset = function (t) {
    if (!this.running || !this.follow) return;
    if (t == null) t = this.ctx.currentTime;
    if (t - this.lastOnset < 0.05) return;
    this.lastOnset = t;
    var P = 60 / this.bpm, lat = this.ctx.outputLatency || this.ctx.baseLatency || 0, err = null;
    this.beatTimes.forEach(function (b) { var e = t - (b + lat); if (err === null || Math.abs(e) < Math.abs(err)) err = e; });
    if (err === null || Math.abs(err) > FOLLOW.window * P) return;
    var shift = Math.max(-FOLLOW.maxShift * P, Math.min(FOLLOW.maxShift * P, err * FOLLOW.phase));
    this.nextTime = Math.max(this.ctx.currentTime + 0.005, this.nextTime + shift);
    var newP = P + err * FOLLOW.period;
    newP = Math.max(P * (1 - FOLLOW.maxRate), Math.min(P * (1 + FOLLOW.maxRate), newP));
    this.setBpm(60 / newP);
    if (this.onTempo) this.onTempo(this.bpm);
    return err;
  };

  /* 力度動態控制（類似編曲琴的 Style Dynamics Control）：伴奏音量跟著你彈的力度走；
     彈得很輕時拿掉反拍腳踏鈸，讓伴奏退到後面 */
  LiveAccomp.DYNAMICS = { off: { label: '關', range: 0 }, mid: { label: '中', range: 0.6 }, wide: { label: '大', range: 1.0 } };
  LiveAccomp.prototype.setDynamics = function (k) {
    this.dynRange = (LiveAccomp.DYNAMICS[k] || LiveAccomp.DYNAMICS.mid).range;
    this._applyDyn();
  };
  /** 每個 note-on 呼叫一次，velocity 0-127 */
  LiveAccomp.prototype.noteVelocity = function (v) {
    this.vel = this.vel * 0.75 + (v / 127) * 0.25;
    this._applyDyn();
  };
  LiveAccomp.prototype._dynGainValue = function () {
    return Math.max(0.25, Math.min(1.6, 1 + this.dynRange * (this.vel - 0.6) * 2));
  };
  LiveAccomp.prototype._applyDyn = function () {
    if (this.dyn) this.dyn.gain.setTargetAtTime(this._dynGainValue(), this.ctx.currentTime, 0.25);
  };

  LiveAccomp.STYLES = STYLES;

  LiveAccomp.prototype._ensureCtx = function () {
    if (this.ctx) return;
    this.ctx = new (window.AudioContext || window.webkitAudioContext)({ latencyHint: 'interactive' });
    this.out = this.ctx.createGain(); this.out.gain.value = this.volume;
    /* 力度增益放在壓縮器之後，否則壓縮器會把力度差壓平 */
    var comp = this.ctx.createDynamicsCompressor();
    this.dyn = this.ctx.createGain(); this.dyn.gain.value = this._dynGainValue();
    this.out.connect(comp); comp.connect(this.dyn); this.dyn.connect(this.ctx.destination);
    this.bassBus = this.ctx.createGain(); this.bassBus.gain.value = this.mix.bass; this.bassBus.connect(this.out);
    this.drumBus = this.ctx.createGain(); this.drumBus.gain.value = this.mix.drum; this.drumBus.connect(this.out);
    var n = this.ctx.sampleRate, buf = this.ctx.createBuffer(1, n, n), d = buf.getChannelData(0);
    for (var i = 0; i < n; i++) d[i] = Math.random() * 2 - 1;
    this.noise = buf;
  };

  LiveAccomp.prototype.setVolume = function (v) { this.volume = v; if (this.out) this.out.gain.value = v; };
  /** 分軌音量：part = 'bass' | 'drum'，v = 0–1.5（1 = 原本的音量）。MIDI 輸出的 bass 用力度反映 */
  LiveAccomp.prototype.setMix = function (part, v) {
    v = Math.max(0, Math.min(1.5, +v));
    if (isNaN(v) || !(part in this.mix)) return;
    this.mix[part] = v;
    var bus = part === 'bass' ? this.bassBus : this.drumBus;
    if (bus) bus.gain.setTargetAtTime(v, this.ctx.currentTime, 0.02);
  };
  LiveAccomp.prototype.setBpm = function (b) { this.bpm = Math.max(40, Math.min(220, +b || 100)); };
  LiveAccomp.prototype.setStyle = function (s) { if (STYLES[s]) this.style = s; };

  /** 待命：等第一個和弦出現才開始（從那一刻算第 1 拍）。必須在使用者點擊時呼叫（瀏覽器音訊解鎖）。 */
  LiveAccomp.prototype.arm = function () {
    this._ensureCtx();
    if (this.ctx.state === 'suspended') this.ctx.resume();
    this.armed = true;
    if (this.getChord()) this._go();
  };

  LiveAccomp.prototype._go = function () {
    this.armed = false; this.running = true; this.paused = false; this.step = 0; this.beatTimes = [];
    this.nextTime = this.ctx.currentTime + 0.03; this.lastActivity = this.ctx.currentTime;
    var self = this;
    this.timer = setInterval(function () { self._schedule(); }, 25);
    this._schedule();
  };

  LiveAccomp.prototype.stop = function () {
    this.armed = false; this.running = false; this.paused = false;
    if (this.timer) clearInterval(this.timer);
    this.timer = null;
    var self = this, now = this.ctx ? this.ctx.currentTime : 0;
    this.voices.forEach(function (v) { self._kill(v, now); });
    this.voices = []; this.lastChordId = null;
  };

  /** 介面在引擎換和弦時呼叫：待命中就開始；播放中 bass 立刻改彈新根音。
   *  已排程（最多提前 120 ms）但還沒響的 bass 音改用新和弦重排，否則換和弦後會先聽到一聲舊和弦。 */
  LiveAccomp.prototype.onChordChange = function () {
    if (this.armed && this.getChord()) { this._go(); return; }
    if (!this.running) return;
    var c = this.getChord();
    if (!c || chordId(c) === this.lastChordId) return;
    this.lastChordId = chordId(c);
    var now = this.ctx.currentTime + 0.005, eighth = 60 / this.bpm / 2, queued = [], self = this;
    this.voices.forEach(function (v) {
      self._kill(v, now);
      if (v.t > now) queued.push(v);
    });
    this.voices = [];
    var soon = false, nextT = null;
    queued.forEach(function (v) {
      self._bass(self._bassMidi(c, v.deg), v.t, v.dur, v.deg);
      if (v.t - now < 0.06) soon = true;
      if (nextT === null || v.t < nextT) nextT = v.t;
    });
    if (!soon) {
      var dur = (nextT !== null ? nextT - now : Math.max(eighth, this.nextTime - now)) * 0.95;
      this._bass(this._bassMidi(c, 'R'), now, Math.max(0.08, dur), 'R');
    }
  };

  LiveAccomp.prototype._schedule = function () {
    var st = STYLES[this.style], eighth = 60 / this.bpm / 2;
    if (this.ctx.currentTime - this.lastActivity > PAUSE_BEATS * 2 * eighth) { this._pause(); return; }
    while (this.nextTime < this.ctx.currentTime + 0.12) {
      var s = this.step % 8, t = this.nextTime;
      if (s % 2 === 0) { this.beatTimes.push(t); if (this.beatTimes.length > 6) this.beatTimes.shift(); }
      if (st.swing && (s % 2)) t += eighth * st.swing;   /* 反拍往後推 = shuffle */
      var c = this.getChord(), b = st.bass[s];
      if (c && b) {
        this._bass(this._bassMidi(c, b), t, eighth * st.len * 0.92, b);
        this.lastChordId = chordId(c);
      }
      var d = st.drum[s], g = st.drumGain || 1;
      if (d.indexOf('k') >= 0) this._kick(t, g);
      if (d.indexOf('s') >= 0) this._snare(t, g);
      var soft = this.dynRange > 0 && this.vel < 0.35;
      if (d.indexOf('h') >= 0 && !(soft && s % 2)) this._hat(t, g * (s % 2 ? 0.6 : 1));
      this.nextTime += eighth; this.step++;
      eighth = 60 / this.bpm / 2;
    }
    this._flushMidi();
  };

  function chordId(c) { return c.root + ':' + c.q + '/' + (c.bass >= 0 ? c.bass : ''); }

  /* 根音放在 E1–D♯2（MIDI 28–39）；三度、五度依和弦性質（含七和弦：m7 / m7b5 / dim7 小三度，m7b5 / dim7 減五度）。
     轉位（c.bass ≥ 0）：根音位置（R、高八度 8）改彈轉位低音，放在根音之上（C/E = E2，不是比根音低的 E1），
     其他音（五度、三度…）照舊，所以 C/E 的流行 8 Beat 是 E E G E E' G */
  var MINOR_3RD = { min: 1, dim: 1, m7: 1, m7b5: 1, dim7: 1 }, FLAT_5TH = { dim: 1, m7b5: 1, dim7: 1 };
  LiveAccomp.prototype._bassMidi = function (c, deg) {
    var base = 28 + ((c.root - 4 + 12) % 12), iv = IV[deg];
    if ((deg === 'R' || deg === '8') && c.bass >= 0 && c.bass !== c.root) iv += (c.bass - c.root + 12) % 12;
    if (deg === '3' && MINOR_3RD[c.q]) iv = 3;
    if (deg === '5' && FLAT_5TH[c.q]) iv = 6;
    return base + iv;
  };

  /* 停掉一個 bass 音：已在響的快速淡出；還沒開始的直接取消（stop 早於 start = 不發聲） */
  LiveAccomp.prototype._kill = function (v, at) {
    if (v.midi) {   /* 還沒送出 → 不送；已在響 → 現在送 note-off */
      if (v.sent && !v.offSent) { v.offSent = true; this._midiSend([0x80 | MIDI_CH, v.note, 0], this._perfAt(Math.max(at, v.t + 0.01))); }
      v.sent = v.offSent = true;
      return;
    }
    try {
      v.g.gain.cancelScheduledValues(at);
      if (v.t > at) { v.o.stop(at); return; }
      v.g.gain.setTargetAtTime(0, at, 0.015);
      v.o.stop(at + 0.1);
    } catch (e) {}
  };

  LiveAccomp.prototype._bass = function (midi, t, dur, deg) {
    if (this.midiOut) {
      if (this.mix.bass <= 0) return;   /* bass 推到 0 = 不送 */
      var vel = Math.round(Math.max(20, Math.min(127, 100 * (this.volume / 0.7) * this.mix.bass * this._dynGainValue())));
      this.voices.push({ midi: true, note: midi, vel: vel, t: t, dur: dur, deg: deg, sent: false, offSent: false });
      this._flushMidi();
      return;
    }
    var ctx = this.ctx, f = 440 * Math.pow(2, (midi - 69) / 12);
    var o = ctx.createOscillator(), lp = ctx.createBiquadFilter(), g = ctx.createGain();
    o.type = 'sawtooth'; o.frequency.value = f;
    lp.type = 'lowpass'; lp.Q.value = 2;
    lp.frequency.setValueAtTime(900, t); lp.frequency.exponentialRampToValueAtTime(260, t + 0.25);
    g.gain.setValueAtTime(0, t); g.gain.linearRampToValueAtTime(0.42, t + 0.008);
    g.gain.setTargetAtTime(0.28, t + 0.01, 0.2);
    g.gain.setTargetAtTime(0, t + dur, 0.03);
    o.connect(lp); lp.connect(g); g.connect(this.bassBus);
    o.start(t); o.stop(t + dur + 0.25);
    var now = ctx.currentTime;
    this.voices = this.voices.filter(function (v) { return v.t + v.dur + 0.3 > now; });
    this.voices.push({ o: o, g: g, t: t, dur: dur, deg: deg });
  };

  LiveAccomp.prototype._kick = function (t, gain) {
    var ctx = this.ctx, o = ctx.createOscillator(), g = ctx.createGain();
    o.frequency.setValueAtTime(140, t); o.frequency.exponentialRampToValueAtTime(42, t + 0.12);
    g.gain.setValueAtTime(0.9 * gain, t); g.gain.exponentialRampToValueAtTime(0.001, t + 0.3);
    o.connect(g); g.connect(this.drumBus); o.start(t); o.stop(t + 0.32);
  };

  LiveAccomp.prototype._noiseHit = function (t, type, freq, gain, decay) {
    var ctx = this.ctx, s = ctx.createBufferSource(), f = ctx.createBiquadFilter(), g = ctx.createGain();
    s.buffer = this.noise; f.type = type; f.frequency.value = freq;
    g.gain.setValueAtTime(gain, t); g.gain.exponentialRampToValueAtTime(0.001, t + decay);
    s.connect(f); f.connect(g); g.connect(this.drumBus);
    s.start(t, Math.random() * 0.5); s.stop(t + decay + 0.02);
  };

  LiveAccomp.prototype._snare = function (t, gain) {
    this._noiseHit(t, 'bandpass', 1800, 0.5 * gain, 0.16);
    var o = this.ctx.createOscillator(), g = this.ctx.createGain();
    o.type = 'triangle'; o.frequency.value = 190;
    g.gain.setValueAtTime(0.3 * gain, t); g.gain.exponentialRampToValueAtTime(0.001, t + 0.08);
    o.connect(g); g.connect(this.drumBus); o.start(t); o.stop(t + 0.1);
  };

  LiveAccomp.prototype._hat = function (t, gain) { this._noiseHit(t, 'highpass', 7000, 0.16 * gain, 0.045); };

  root.LiveAccomp = LiveAccomp;
})(window);
