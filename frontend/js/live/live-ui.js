/* live-ui.js — 分頁音訊擷取 + 即時和弦 HUD (Phase 1 prototype) */
(function () {
  'use strict';
  var BUILD = 27;
  var $ = function (id) { return document.getElementById(id); };
  var NAMES = ['C', 'D♭', 'D', 'E♭', 'E', 'F', 'F♯', 'G', 'A♭', 'A', 'B♭', 'B'];
    var POS = { 'IV': [100, 40], 'I': [185, 40], 'V': [270, 40], 'ii': [100, 115], 'vi': [185, 115], 'iii': [270, 115], 'vii°': [30, 40], 'X': [30, 115] };
  var DIA = ['I', 'ii', 'iii', 'IV', 'V', 'vi', 'vii°'];
  var engine = null, ac = null, stream = null, node = null, hud = null, refs = {}, lastState = null;

  /* 和弦功能著色（與 player 和弦卡同一套 chord-function.js）：
     主調 T 金 / S 綠 / D 橘、五度圈（次屬）藍、過渡/借用 粉紅 */
  var FN_COLOR = { tonic: '#ffc83d', sub: '#81c784', dom: '#ff8a65', secdom: '#6ec6ff', pass: '#ff6fb5' };
  var FN_LABEL = { tonic: '主調・主', sub: '主調・下屬', dom: '主調・屬', secdom: '五度圈', pass: '過渡/借用' };
  var KIND_LABEL = { borrowed: '借用', passing: '經過', chromatic: '過渡' };
  function keyStr(k) { return LiveChordEngine.noteName(k.tonic, k.flats) + (k.mode === 'minor' ? 'm' : ''); }
  function fnOf(names, key, openEnd) {
    if (!window.ChordFunction || !names.length) return [];
    return ChordFunction.classify(names.map(function (n) { return { chord: n }; }), function () { return key; }, { openEnd: openEnd });
  }

  function setStatus(msg, err) { var s = $('status'); s.textContent = msg || ''; s.className = err ? 'err' : ''; }

function showDetecting(silent) {
    if (!hud) return;
    refs.chordName.textContent = silent ? '等待音訊…' : (midi ? '左手按一個和弦…' : '偵測中…');
    refs.chordName.className = 'chord-name dim';
    refs.chordRoman.textContent = '';
    refs.bassName.textContent = '';
    refs.nextLine.textContent = '';
    refs.wheel.innerHTML = '';
    refs.histLine.textContent = '';
  }

  /* ---------- HUD ---------- */
  function buildHud() {
    hud = document.createElement('div');
    hud.className = 'hud';
    hud.innerHTML =
      '<div class="hud-bar">' +
      '<span class="opt">調</span><select class="opt" id="selTonic"></select>' +
      '<select class="opt" id="selMode"><option value="major">大調</option><option value="minor">小調</option></select>' +
      '<label class="opt"><input type="checkbox" id="chkAuto" checked>自動</label>' +
      '<span class="grow"></span><button class="ib" id="btnNewSong" title="換曲：清除上一首的和弦與學到的進行">↺</button><button class="ib" id="btnToggle" title="收合／展開">▾</button></div>' +
      '<div class="hud-main"><div class="chord-name dim" id="chordName">—</div>' +
      '<div class="chord-sub"><span id="chordRoman"></span><span id="bassName"></span></div></div>' +
      '<div class="next-line" id="nextLine"></div>' +
      '<svg class="wheel" id="wheel" viewBox="0 0 330 150"></svg>' +
      '<div class="hist" id="histLine"></div>';
    $('hudHome').appendChild(hud);
    ['selTonic', 'selMode', 'chkAuto', 'btnNewSong', 'btnToggle', 'chordName', 'chordRoman', 'bassName', 'nextLine', 'wheel', 'histLine'].forEach(function (id) { refs[id] = hud.querySelector('#' + id); });
    NAMES.forEach(function (n, i) { var o = document.createElement('option'); o.value = i; o.textContent = n; refs.selTonic.appendChild(o); });
    try {
      var saved = JSON.parse(localStorage.getItem('livechord_live_key') || 'null');
      if (saved) { refs.chkAuto.checked = !!saved.auto; refs.selTonic.value = saved.tonic; refs.selMode.value = saved.mode; }
    } catch (e) {}
    var apply = function () {
      var auto = refs.chkAuto.checked;
      refs.selTonic.disabled = refs.selMode.disabled = auto;
      if (engine) engine.setKey(auto ? null : { tonic: +refs.selTonic.value, mode: refs.selMode.value });
      try { localStorage.setItem('livechord_live_key', JSON.stringify({ auto: auto, tonic: +refs.selTonic.value, mode: refs.selMode.value })); } catch (e) {}
    };
    refs.btnNewSong.addEventListener('click', function () { if (engine) engine.resetSong(); showDetecting(false); });
    refs.chkAuto.addEventListener('change', apply);
    refs.selTonic.addEventListener('change', apply);
    refs.selMode.addEventListener('change', apply);
    var toggle = function () {
      hud.classList.toggle('mini');
      refs.btnToggle.textContent = hud.classList.contains('mini') ? '▴' : '▾';
      
    };
    refs.btnToggle.addEventListener('click', toggle);
    refs.chordName.addEventListener('click', toggle);
    apply();
  }

  function arrow(from, to, p) {
    var a = POS[from], b = POS[to];
    if (!a || !b || from === to) return '';
    var dx = b[0] - a[0], dy = b[1] - a[1], len = Math.sqrt(dx * dx + dy * dy), ux = dx / len, uy = dy / len;
    var r1 = rad(from) + 3, r2 = rad(to) + 4;
    var x1 = a[0] + ux * r1, y1 = a[1] + uy * r1, x2 = b[0] - ux * r2, y2 = b[1] - uy * r2;
    var w = 1.5 + p * 7, hs = 6 + p * 7, col = 'rgba(255,200,61,' + (0.35 + p * 0.6).toFixed(2) + ')';
    var hx = x2 - ux * hs, hy = y2 - uy * hs, px = -uy * hs * 0.55, py = ux * hs * 0.55;
    return '<line x1="' + x1.toFixed(1) + '" y1="' + y1.toFixed(1) + '" x2="' + hx.toFixed(1) + '" y2="' + hy.toFixed(1) +
      '" stroke="' + col + '" stroke-width="' + w.toFixed(1) + '" stroke-linecap="round"/>' +
      '<polygon points="' + x2.toFixed(1) + ',' + y2.toFixed(1) + ' ' + (hx + px).toFixed(1) + ',' + (hy + py).toFixed(1) + ' ' + (hx - px).toFixed(1) + ',' + (hy - py).toFixed(1) + '" fill="' + col + '"/>';
  }

  /* 主要和弦（順階）大而粗；過渡/借用和弦（X 節點）小、虛線、粉紅 */
  function rad(key) { return (key === 'I' || key === 'IV' || key === 'V') ? 27 : (key === 'X' ? 16 : 23); }

  function node_(key, label, roman, cls) {
    var p = POS[key], r = rad(key), main = key !== 'X', home = key === 'I';
    var fill = '#262b36', stroke = '#4a5266', tc = '#e3e8f2', sw = (key === 'I' || key === 'IV' || key === 'V') ? 2.5 : 1.5, dash = '';
    if (cls === 'cur') { fill = '#ffc83d'; stroke = '#fff0b8'; tc = '#1a1a1a'; sw = 4; }
    else if (cls && cls.indexOf('curfn-') === 0) { fill = FN_COLOR[cls.slice(6)]; stroke = '#ffffff'; tc = '#1a1a1a'; sw = 2.5; }
    else if (cls === 'curpass') { fill = '#ff6fb5'; stroke = '#ffb3d9'; tc = '#1a1a1a'; sw = 2; dash = ' stroke-dasharray="3 2"'; }
    else if (cls === 'next') { stroke = '#ffc83d'; sw = 3.5; }
    else if (cls === 'nextpass') { stroke = '#ff6fb5'; sw = 2; dash = ' stroke-dasharray="3 2"'; }
    else if (cls === 'ghost') { tc = '#4a5163'; stroke = '#343a49'; sw = 1; dash = ' stroke-dasharray="3 2"'; }
    var fs = main ? (label.length > 3 ? 13 : (r >= 27 ? 22 : 18)) : 11;
    var out = '';
    if (home) out += '<circle cx="' + p[0] + '" cy="' + p[1] + '" r="' + (r + 5) + '" fill="none" stroke="#ffc83d" stroke-opacity=".35" stroke-width="1.5"/>';
    if (cls === 'cur') out += '<circle cx="' + p[0] + '" cy="' + p[1] + '" r="' + (r + 6) + '" fill="#ffc83d" fill-opacity=".18"/>';
    out += '<circle cx="' + p[0] + '" cy="' + p[1] + '" r="' + r + '" fill="' + fill + '" stroke="' + stroke + '" stroke-width="' + sw + '"' + dash + '/>' +
      '<text x="' + p[0] + '" y="' + (p[1] + (main ? 2 : 1)) + '" text-anchor="middle" font-size="' + fs + '" font-weight="800" fill="' + tc + '">' + label + '</text>' +
      '<text x="' + p[0] + '" y="' + (p[1] + (main ? 16 : 11)) + '" text-anchor="middle" font-size="' + (main ? 10 : 7.5) + '" fill="' + tc + '" opacity=".8">' + roman + '</text>';
    return out;
  }

  function render(st) {
    if (!hud) return;
    lastState = st;
    var cur = st.chord, nameEl = refs.chordName;
    /* 只有「還沒有和弦」（剛開始/換曲/長時間無聲後）才顯示偵測中；和弦切換確認期間保持顯示原和弦，避免閃爍 */
    if (!cur) {
      showDetecting(st.silent);
      return;
    }
    if (!cur) { nameEl.textContent = '—'; nameEl.className = 'chord-name dim'; refs.chordRoman.textContent = st.silent ? '（無聲）' : '分析中…'; refs.bassName.textContent = ''; }
    else {
      var fnHist = fnOf(st.history.map(function (h) { return h.name; }), keyStr(st.key), true);
      var fn = fnHist[fnHist.length - 1] || fnOf([cur.name], keyStr(st.key), true)[0];
      nameEl.textContent = cur.name + (st.invBass >= 0 ? '/' + LiveChordEngine.noteName(st.invBass, st.key.flats) : '');
      nameEl.className = 'chord-name' + (fn ? ' fn-' + fn.cls : (cur.diatonic ? '' : ' pass')) + (st.silent ? ' dim' : '');
      if (fn) {
        var lab = fn.kind ? KIND_LABEL[fn.kind] : FN_LABEL[fn.cls];
        var hint = fn.tentative ? '（→ ' + LiveChordEngine.noteName(fn.target, st.key.flats) + '？）' : '';
        refs.chordRoman.innerHTML = '級數 <b>' + fn.roman + '</b>　<b style="color:' + FN_COLOR[fn.cls] + '">' + lab + '</b>' + hint;
      } else {
        refs.chordRoman.innerHTML = '級數 <b>' + cur.roman + '</b>' + (cur.diatonic ? '' : '　<b style="color:#ff6fb5">過渡/借用</b>');
      }
      refs.bassName.innerHTML = '根音 <b>' + cur.rootName + '</b>　調 <b>' + st.key.name + '</b>' + (st.key.auto ? '（自動 ' + Math.round(st.key.conf * 100) + '%）' : '（鎖定）');
    }
    refs.nextLine.innerHTML = st.next.length ? '→ ' + st.next.map(function (n) {
      var nf = cur ? fnOf([cur.name, n.name], keyStr(st.key), true)[1] : null;
      var style = nf ? ' style="color:' + FN_COLOR[nf.cls] + '"' : '';
      return '<span class="c' + (n.diatonic ? '' : ' pass') + '"' + style + '>' + n.name + '</span> ' + Math.round(n.p * 100) + '%';
    }).join('　') : '';
    if (!hud.classList.contains('mini')) {
      if (refs.chkAuto.checked) { /* 自動模式：下拉同步顯示偵測到的調 */
        refs.selTonic.value = st.key.tonic; refs.selMode.value = st.key.mode;
      }
      var svg = '', fromKey = null, nextKeys = {}, curKey = null, xLabel = '', xRoman = '', xCls = 'ghost';
      if (cur) { curKey = cur.diatonic ? cur.roman : 'X'; }
      st.next.forEach(function (n) { nextKeys[n.diatonic ? n.roman : 'X'] = n; });
      var curFn = cur ? fnOf(st.history.map(function (h) { return h.name; }), keyStr(st.key), true).pop() : null;
      if (cur && !cur.diatonic) { xLabel = cur.name; xRoman = curFn ? curFn.roman : cur.roman; xCls = curFn && curFn.cls !== 'pass' ? 'curfn-' + curFn.cls : 'curpass'; }  /* 小調的 V（和聲小調）引擎算非順階，仍依功能上色 */
      else if (nextKeys.X) { xLabel = nextKeys.X.name; xRoman = nextKeys.X.roman; xCls = 'nextpass'; }
      st.next.forEach(function (n) { if (curKey) svg += arrow(curKey, n.diatonic ? n.roman : 'X', n.p); });
      DIA.forEach(function (r) {
        var c = engine.romanToChord(r), cls = '';
        if (cur && cur.diatonic && cur.roman === r) cls = 'cur'; else if (nextKeys[r]) cls = 'next';
        svg += node_(r, c.name, r, cls);
      });
      svg += node_('X', xLabel || '·', xRoman || '過渡', xLabel ? xCls : 'ghost');
      refs.wheel.innerHTML = svg;
      var hn = st.history.map(function (h) { return h.name; }), hf = fnOf(hn, keyStr(st.key), true), h0 = Math.max(0, hn.length - 8);
      refs.histLine.innerHTML = hn.slice(h0).map(function (n, i) {
        var f = hf[h0 + i];
        return f ? '<span style="color:' + FN_COLOR[f.cls] + '">' + n + '</span>' : n;
      }).join(' → ');
    }
  }

  /* ---------- 音訊擷取 ---------- */
  var WORKLET = 'class Cap extends AudioWorkletProcessor{constructor(o){super();var p=o.processorOptions;this.N=p.N;this.hop=p.hop;this.buf=new Float32Array(this.N);this.w=0;this.cnt=0;this.filled=0;this.z=new Float32Array(128);}' +
    'process(inputs){var inp=inputs[0],a=(inp&&inp[0])||this.z,b=(inp&&inp[1])||a;for(var i=0;i<a.length;i++){this.buf[this.w]=(a[i]+b[i])*0.5;this.w=(this.w+1)%this.N;this.cnt++;if(this.filled<this.N)this.filled++;}' +
    'if(this.cnt>=this.hop&&this.filled>=this.N){this.cnt=0;var out=new Float32Array(this.N);out.set(this.buf.subarray(this.w));out.set(this.buf.subarray(0,this.w),this.N-this.w);this.port.postMessage(out,[out.buffer]);}return true;}}' +
    'registerProcessor("live-cap",Cap);';

  async function start() {
    if (!window.isSecureContext) { setStatus('需要在 localhost 或 https 開啟此頁（瀏覽器限制），目前網址無法擷取音訊。', true); return; }
    try {
      stream = await navigator.mediaDevices.getDisplayMedia({
        video: { width: 320, height: 180, frameRate: 1 },
        audio: { echoCancellation: false, noiseSuppression: false, autoGainControl: false },
        systemAudio: 'include', selfBrowserSurface: 'exclude'
      });
    } catch (e) { setStatus('已取消或被拒絕：' + e.message, true); return; }
    if (!stream.getAudioTracks().length) {
      stream.getTracks().forEach(function (t) { t.stop(); });
      setStatus('沒有取得音訊。請重選，並勾選「同時分享分頁音訊」（要選「分頁」，不是視窗）。', true); return;
    }
    ac = new (window.AudioContext || window.webkitAudioContext)({ latencyHint: 'interactive' });
    var N = 16384, hopSec = 0.125;
    engine = new LiveChordEngine({ sampleRate: ac.sampleRate, fftSize: N, hopSec: hopSec });
      showDetecting();
    hud.querySelector('#chkAuto').dispatchEvent(new Event('change'));
    var url = URL.createObjectURL(new Blob([WORKLET], { type: 'application/javascript' }));
    await ac.audioWorklet.addModule(url);
    var src = ac.createMediaStreamSource(new MediaStream(stream.getAudioTracks()));
    node = new AudioWorkletNode(ac, 'live-cap', { numberOfInputs: 1, numberOfOutputs: 1, outputChannelCount: [1],
      processorOptions: { N: N, hop: Math.round(ac.sampleRate * hopSec) } });
    node.port.onmessage = function (e) { render(engine.processFrame(new Float32Array(e.data))); };
    var mute = ac.createGain(); mute.gain.value = 0;
    src.connect(node); node.connect(mute); mute.connect(ac.destination);
    stream.getAudioTracks()[0].addEventListener('ended', stop);
    $('btnStart').disabled = true; $('btnStop').disabled = false;
    setStatus('擷取中（' + Math.round(ac.sampleRate / 1000) + ' kHz）。播放音樂後數秒內會出現和弦。');
  }

  function stop() {
    try { if (node) node.disconnect(); } catch (e) {}
    if (stream) stream.getTracks().forEach(function (t) { t.stop(); });
    if (ac) ac.close();
    node = stream = ac = null;
    $('btnStart').disabled = false; $('btnStop').disabled = true;
    setStatus('已停止。');
  }

  /* ---------- MIDI 鍵盤（你彈，AI 跟） ---------- */
  var midi = null, midiIn = null, mem = new LiveChordEngine.NoteMemory(), evalTimer = null, accomp = null, taps = [], resumePending = false;
  var MIDI_KEY = 'livechord_live_midi';
  function midiCfg() { try { return JSON.parse(localStorage.getItem(MIDI_KEY) || '{}'); } catch (e) { return {}; } }
  function saveMidiCfg() {
    try {
      localStorage.setItem(MIDI_KEY, JSON.stringify({ input: $('selMidiIn').value, chordSplit: +$('selSplit').value,
        style: $('selAccStyle').value, bassOut: bassOutPicked ? ($('selAccOut').value || 'synth') : midiCfg().bassOut, dyn: $('selDyn').value, follow: $('chkFollow').checked, bpm: +$('inBpm').value, vol: +$('inAccVol').value, mixDrum: +$('inMixDrum').value, mixBass: +$('inMixBass').value }));
    } catch (e) {}
  }
  function noteLabel(m) { return NAMES[m % 12] + (Math.floor(m / 12) - 1); }

  /* bass 音色：MIDI 輸出埠清單（插拔時更新）；選擇記在 localStorage，埠不在時退回瀏覽器合成。
     還沒選過（沒有存檔）時預設跟輸入同名的鍵盤（接 AstroLab 就用 AstroLab 的音色）；選過「瀏覽器合成」就尊重。
     只有使用者親手改這個選單才存（bassOutPicked），選「瀏覽器合成」存成 'synth'；
     改別的設定（音量、BPM…）時不能把當下的選單值一起存進去——build 25 就這樣把還沒選到鍵盤時的 '' 存成了「選過合成」。
     所以存檔是 '' 或沒有都當「沒選過」 */
  var bassOutPicked = false;
  function fillOutputs() {
    var sel = $('selAccOut'), saved = midiCfg().bassOut, want = sel.options.length > 1 ? sel.value : saved;
    if (want === 'synth') want = '';
    else if (!want && !bassOutPicked) {
      var inNames = []; midi.inputs.forEach(function (p) { inNames.push(p.name); });
      want = '';
      midi.outputs.forEach(function (p) { if (!want && inNames.indexOf(p.name) >= 0) want = p.id; });
    }
    while (sel.options.length > 1) sel.remove(1);
    midi.outputs.forEach(function (p) { var o = document.createElement('option'); o.value = p.id; o.textContent = p.name; sel.appendChild(o); });
    sel.value = midi.outputs.has(want) ? want : '';
    applyOut();
  }
  function applyOut() {
    if (!accomp || !midi) return;
    var id = $('selAccOut').value;
    accomp.setMidiOut(id ? midi.outputs.get(id) : null);
    if (accomp.running) setStatus(accRunningText());
  }
  /* 狀態列寫出 bass 從哪裡出聲：選錯或沒選到鍵盤時一眼看得出來 */
  function accRunningText() {
    var sel = $('selAccOut'), out = sel.value ? sel.options[sel.selectedIndex].textContent : '瀏覽器合成';
    return '伴奏中（' + Math.round(accomp.bpm) + ' BPM，bass：' + out + '）。';
  }
  function fillInputs() {
    fillOutputs();
    var sel = $('selMidiIn'), want = sel.value || midiCfg().input, ids = [];
    sel.innerHTML = '';
    midi.inputs.forEach(function (inp) {
      var o = document.createElement('option'); o.value = inp.id; o.textContent = inp.name; sel.appendChild(o); ids.push(inp.id);
    });
    sel.disabled = !ids.length;
    if (!ids.length) { setStatus('找不到 MIDI 輸入裝置。請確認鍵盤已接上 USB 並開機。', true); pickInput(null); return; }
    sel.value = ids.indexOf(want) >= 0 ? want : ids[0];
    /* 埠狀態改變（包括第一次送 MIDI 輸出時打開輸出埠）也會呼叫這裡：輸入沒換就不重接，
       否則按著的鍵被清空、伴奏 bass 一開始送出就把使用者正按著的和弦洗掉 */
    if (midiIn && midiIn.id === sel.value) return;
    pickInput(sel.value);
  }
  function pickInput(id) {
    if (midiIn) midiIn.onmidimessage = null;
    midiIn = id ? midi.inputs.get(id) : null;
    mem.notes = {}; mem.pedalDown = false;
    if (midiIn) {
      midiIn.onmidimessage = function (e) { onMidi(e.data); };
      setStatus('已連接 ' + midiIn.name + '。鋼琴曲或左手和弦＋右手旋律都可以；按「開始伴奏」後彈第一個和弦就開始。');
    }
  }

  /* auto = 網頁載入時自動呼叫：有鍵盤才進入 MIDI 模式，沒有就安靜等待（之後插上鍵盤會自動連接），
     失敗不顯示錯誤（使用者可能只想用音訊擷取）。Chrome 第一次會詢問 MIDI 權限，之後記住。 */
  var midiMode = false;
  async function connectMidi(auto) {
    if (!navigator.requestMIDIAccess) { if (!auto) setStatus('此瀏覽器不支援 Web MIDI，請用 Chrome 或 Edge。', true); return; }
    if (!midi) {
      try { midi = await navigator.requestMIDIAccess(); } catch (e) { midi = null; if (!auto) setStatus('MIDI 權限被拒絕：' + e.message, true); return; }
    }
    if (midiMode) return;
    if (auto && !midi.inputs.size) {
      /* 還沒有鍵盤：等插上時自動連接（正在擷取音訊時不打斷） */
      midi.onstatechange = function () { if (!midiMode && !ac && midi.inputs.size) connectMidi(true); };
      return;
    }
    midiMode = true;
    if (ac) stop();
    engine = new LiveChordEngine({ confirmFrames: 1, margin: 0.03, warmFrames: 0, sevenths: true });
    refs.chkAuto.dispatchEvent(new Event('change'));
    showDetecting(false);
    midi.onstatechange = fillInputs;
    fillInputs();
    $('btnStart').disabled = true; $('btnMidi').disabled = true; $('btnAcc').disabled = false;
  }

  function onMidi(d) {
    if (accomp && accomp.isEcho(d)) return;   /* 鍵盤傳回來的伴奏 bass，不是使用者彈的 */
    var cmd = d[0] & 0xf0, n = d[1], v = d[2], t = performance.now() / 1000;
    if (cmd === 0x90 && v > 0) { mem.noteOn(n, t); resumePending = true; if (accomp) { accomp.touch(); accomp.noteVelocity(v); accomp.onUserOnset(); } }
    else if (cmd === 0x80 || cmd === 0x90) mem.noteOff(n, t);
    else if (cmd === 0xb0 && n === 64) mem.pedal(v >= 64, t);   /* 延音踏板 */
    else return;
    /* 30 ms 合併：分解和弦／手指先後落下時，不會先判成半個和弦 */
    clearTimeout(evalTimer);
    evalTimer = setTimeout(evalNotes, 30);
  }

  function chordKey() { return engine && engine.cur ? engine.cur.id + '/' + engine.invBass : null; }
  function evalNotes() {
    if (!engine) return;
    var t = performance.now() / 1000, w = mem.weights(t, +$('selSplit').value);
    var prev = chordKey(), st = engine.processWeighted(w.chroma, w.bassPc, w.melody, t, w);
    render(st);
    w.held.sort(function (a, b) { return a - b; });
    /* 只列使用者正按著的鍵（不分左右手：全鍵盤判和弦，不知道哪隻手彈的） */
    $('midiNotes').innerHTML = '按鍵 <b>' + (w.held.map(noteLabel).join(' ') || '—') + '</b>' + (mem.pedalDown ? '　踏板' : '');
    /* 放開的音還在衰減：每 120 ms 重算一次，直到記憶清空 */
    clearTimeout(evalTimer);
    if (w.active.length) evalTimer = setTimeout(evalNotes, 120);
    if (!accomp) return;
    if (w.held.length) accomp.touch();   /* 按住和弦（長音）算還在彈，不會自動暫停 */
    var resume = accomp.paused && resumePending && st.chord;
    resumePending = false;
    if (resume || chordKey() !== prev) {   /* 換和弦或換轉位（C → C/E）都讓 bass 立刻跟上 */
      var wasArmed = accomp.armed;
      accomp.onChordChange();   /* 待命／暫停中 → 從第 1 拍開始；播放中 → bass 跟新和弦 */
      if (wasArmed && accomp.running) setStatus(accRunningText());
    }
  }

  function setupMidiUi() {
    var cfg = midiCfg(), sp = $('selSplit');
    /* 預設「全部琴鍵」：左手單音 bass + 右手三和弦（最常見彈法）也能判對；最低音當 bass。
       「低於 X」= 只看左手，右手旋律只參與調性判斷 */
    var o = document.createElement('option'); o.value = 128; o.textContent = '全部琴鍵'; sp.appendChild(o);
    for (var m = 48; m <= 72; m++) {
      o = document.createElement('option'); o.value = m; o.textContent = '只看低於 ' + noteLabel(m) + (m === 60 ? '（中央 C）' : ''); sp.appendChild(o);
    }
    sp.value = cfg.chordSplit || 128;
    Object.keys(LiveAccomp.STYLES).forEach(function (k) {
      var o = document.createElement('option'); o.value = k; o.textContent = LiveAccomp.STYLES[k].label; $('selAccStyle').appendChild(o);
    });
    if (cfg.style && LiveAccomp.STYLES[cfg.style]) $('selAccStyle').value = cfg.style;
    Object.keys(LiveAccomp.DYNAMICS).forEach(function (k) {
      var o = document.createElement('option'); o.value = k; o.textContent = LiveAccomp.DYNAMICS[k].label; $('selDyn').appendChild(o);
    });
    $('selDyn').value = LiveAccomp.DYNAMICS[cfg.dyn] ? cfg.dyn : 'mid';
    if (cfg.bpm) $('inBpm').value = cfg.bpm;
    if (cfg.vol != null) $('inAccVol').value = cfg.vol;
    if (cfg.mixDrum != null) $('inMixDrum').value = cfg.mixDrum;
    if (cfg.mixBass != null) $('inMixBass').value = cfg.mixBass;
    $('chkFollow').checked = cfg.follow !== false;
    accomp = new LiveAccomp(function () { return engine && engine.cur ? { root: engine.cur.root, q: engine.cur.q, bass: engine.invBass } : null; });
    var sync = function () {
      accomp.setStyle($('selAccStyle').value); accomp.setBpm($('inBpm').value); accomp.setVolume($('inAccVol').value / 100);
      accomp.setMix('drum', $('inMixDrum').value / 100); accomp.setMix('bass', $('inMixBass').value / 100);
      accomp.setDynamics($('selDyn').value); accomp.setFollow($('chkFollow').checked);
      mem.tau = Math.max(0.3, 60 / accomp.bpm * 0.8);   /* 放開的音約撐 1 拍：分解和弦湊得起來，又不拖到下一個和弦 */
      applyOut();
      saveMidiCfg();
    };
    ['selAccOut', 'selAccStyle', 'selDyn', 'chkFollow', 'inBpm', 'inAccVol', 'inMixDrum', 'inMixBass', 'selSplit'].forEach(function (id) { $(id).addEventListener('change', sync); });
    ['inAccVol', 'inMixDrum', 'inMixBass'].forEach(function (id) { $(id).addEventListener('input', sync); });
    $('selSplit').addEventListener('change', evalNotes);
    $('selAccOut').addEventListener('change', function () { bassOutPicked = true; saveMidiCfg(); });
    $('selMidiIn').addEventListener('change', function () { pickInput(this.value); saveMidiCfg(); });
    sync();
    /* 跟隨中的速度即時寫回 BPM 欄（停止伴奏後下次從這個速度開始） */
    accomp.onTempo = function (b) { $('inBpm').value = Math.round(b); };
    accomp.onMidiError = function (e) { setStatus('bass 送不到 ' + $('selAccOut').options[$('selAccOut').selectedIndex].textContent + '：' + e.message + '。請確認鍵盤已接上，或改選「瀏覽器合成」。', true); };
    accomp.onPause = function () { setStatus('伴奏暫停（停止彈奏一小節）：再彈就從第 1 拍繼續。'); };
    $('btnMidi').addEventListener('click', function () { connectMidi(false); });
    $('btnTap').addEventListener('click', function () {
      var t = performance.now();
      taps = taps.filter(function (x) { return t - x < 2500; }); taps.push(t);
      if (taps.length >= 4) {
        $('inBpm').value = Math.round(60000 * (taps.length - 1) / (t - taps[0]));
        sync();
      }
    });
    $('btnAcc').addEventListener('click', function () {
      if (accomp.running || accomp.armed) {
        accomp.stop(); this.textContent = '開始伴奏';
        setStatus('伴奏已停止。');
      } else {
        accomp.arm(); this.textContent = '停止伴奏';
        setStatus(accomp.running ? accRunningText() : '伴奏待命：左手彈下第一個和弦就從第 1 拍開始。');
      }
    });
  }

  window.addEventListener('error', function (e) { setStatus('頁面錯誤：' + e.message, true); });
  window.addEventListener('unhandledrejection', function (e) { setStatus('錯誤：' + (e.reason && e.reason.message || e.reason), true); });
  var tag = document.createElement('div');
  tag.style.cssText = 'color:#5b6478;font-size:11px;margin-top:6px';
  tag.textContent = 'build ' + BUILD + (window.isSecureContext ? '' : ' · 非安全來源');
  document.getElementById('page').appendChild(tag);
  buildHud();
  setupMidiUi();
  connectMidi(true);
  $('btnStart').addEventListener('click', start);
  $('btnStop').addEventListener('click', stop);

  window.__livechord = { get engine() { return engine; }, setEngine: function (e) { engine = e; }, render: render,
    midiMessage: onMidi, get accomp() { return accomp; } };
})();
