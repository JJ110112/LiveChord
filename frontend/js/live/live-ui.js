/* live-ui.js — 分頁音訊擷取 + 即時和弦 HUD (Phase 1 prototype) */
(function () {
  'use strict';
  var BUILD = 9;
  var $ = function (id) { return document.getElementById(id); };
  var NAMES = ['C', 'D♭', 'D', 'E♭', 'E', 'F', 'F♯', 'G', 'A♭', 'A', 'B♭', 'B'];
    var POS = { 'IV': [100, 40], 'I': [185, 40], 'V': [270, 40], 'ii': [100, 115], 'vi': [185, 115], 'iii': [270, 115], 'vii°': [30, 40], 'X': [30, 115] };
  var DIA = ['I', 'ii', 'iii', 'IV', 'V', 'vi', 'vii°'];
  var engine = null, ac = null, stream = null, node = null, hud = null, refs = {}, lastState = null;

  function setStatus(msg, err) { var s = $('status'); s.textContent = msg || ''; s.className = err ? 'err' : ''; }

function showDetecting(silent) {
    if (!hud) return;
    refs.chordName.textContent = silent ? '等待音訊…' : '偵測中…';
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
      nameEl.textContent = cur.name;
      nameEl.className = 'chord-name' + (cur.diatonic ? '' : ' pass') + (st.silent ? ' dim' : '');
      refs.chordRoman.innerHTML = '級數 <b>' + cur.roman + '</b>' + (cur.diatonic ? '' : '　<b style="color:#ff6fb5">過渡/借用</b>');
      refs.bassName.innerHTML = '根音 <b>' + cur.rootName + '</b>　調 <b>' + st.key.name + '</b>' + (st.key.auto ? '（自動 ' + Math.round(st.key.conf * 100) + '%）' : '（鎖定）');
    }
    refs.nextLine.innerHTML = st.next.length ? '→ ' + st.next.map(function (n) {
      return '<span class="c' + (n.diatonic ? '' : ' pass') + '">' + n.name + '</span> ' + Math.round(n.p * 100) + '%';
    }).join('　') : '';
    if (!hud.classList.contains('mini')) {
      if (refs.chkAuto.checked) { /* 自動模式：下拉同步顯示偵測到的調 */
        refs.selTonic.value = st.key.tonic; refs.selMode.value = st.key.mode;
      }
      var svg = '', fromKey = null, nextKeys = {}, curKey = null, xLabel = '', xRoman = '', xCls = 'ghost';
      if (cur) { curKey = cur.diatonic ? cur.roman : 'X'; }
      st.next.forEach(function (n) { nextKeys[n.diatonic ? n.roman : 'X'] = n; });
      if (cur && !cur.diatonic) { xLabel = cur.name; xRoman = cur.roman; xCls = 'curpass'; }
      else if (nextKeys.X) { xLabel = nextKeys.X.name; xRoman = nextKeys.X.roman; xCls = 'nextpass'; }
      st.next.forEach(function (n) { if (curKey) svg += arrow(curKey, n.diatonic ? n.roman : 'X', n.p); });
      DIA.forEach(function (r) {
        var c = engine.romanToChord(r), cls = '';
        if (cur && cur.diatonic && cur.roman === r) cls = 'cur'; else if (nextKeys[r]) cls = 'next';
        svg += node_(r, c.name, r, cls);
      });
      svg += node_('X', xLabel || '·', xRoman || '過渡', xLabel ? xCls : 'ghost');
      refs.wheel.innerHTML = svg;
      refs.histLine.textContent = st.history.slice(-8).map(function (h) { return h.name; }).join(' → ');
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

  window.addEventListener('error', function (e) { setStatus('頁面錯誤：' + e.message, true); });
  window.addEventListener('unhandledrejection', function (e) { setStatus('錯誤：' + (e.reason && e.reason.message || e.reason), true); });
  var tag = document.createElement('div');
  tag.style.cssText = 'color:#5b6478;font-size:11px;margin-top:6px';
  tag.textContent = 'build ' + BUILD + (window.isSecureContext ? '' : ' · 非安全來源');
  document.getElementById('page').appendChild(tag);
  buildHud();
  $('btnStart').addEventListener('click', start);
  $('btnStop').addEventListener('click', stop);
  
  window.__livechord = { get engine() { return engine; }, setEngine: function (e) { engine = e; }, render: render };
})();
