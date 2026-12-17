// node tools/test_live_engine.js — 以合成音訊驗證即時和弦引擎
const Engine = require('../frontend/js/live/live-engine.js');
const sr = 48000, hop = 0.125, N = 16384;
const midi2f = m => 440 * Math.pow(2, (m - 69) / 12);
function chordNotes(root, q) { // root: pc
  const iv = q === 'min' ? [0, 3, 7] : [0, 4, 7];
  const base = 48 + ((root - 48) % 12 + 12) % 12; // C3..B3
  return { bass: base - 12, notes: iv.map(i => base + i).concat([base + 12 + iv[0]]) };
}
function synth(prog, secEach, loops, noise) {
  const total = prog.length * loops * secEach, buf = new Float32Array(Math.floor(total * sr)), truth = [];
  let seed = 12345; const rnd = () => (seed = (seed * 1664525 + 1013904223) >>> 0) / 4294967296 - 0.5;
  for (let l = 0; l < loops; l++) prog.forEach((c, pi) => {
    const t0 = (l * prog.length + pi) * secEach, n = chordNotes(c[0], c[1]);
    truth.push({ t0, t1: t0 + secEach, id: c[0] + ':' + c[1] });
    const i0 = Math.floor(t0 * sr), i1 = Math.floor((t0 + secEach) * sr);
    const all = n.notes.map(m => [midi2f(m), 0.10]).concat([[midi2f(n.bass), 0.18]]);
    for (let i = i0; i < i1; i++) {
      let s = 0; const tt = i / sr;
      for (const [f, a] of all) for (let h = 1; h <= 5; h++) s += a / h * Math.sin(2 * Math.PI * f * h * tt);
      buf[i] = s + rnd() * noise;
    }
  });
  return { buf, truth };
}
function run(name, prog, loops, lock, expectKey) {
  const { buf, truth } = synth(prog, 2, loops, 0.04);
  const eng = new Engine({ sampleRate: sr, fftSize: N, hopSec: hop });
  if (lock) eng.setKey(lock);
  let ok = 0, tot = 0, last;
  for (let t = N / sr; t < buf.length / sr; t += hop) {
    const end = Math.floor(t * sr), st = eng.processFrame(buf.subarray(end - N, end)); last = st;
    const tr = truth.find(x => t - N / sr / 2 >= x.t0 + 1.0 && t - N / sr / 2 < x.t1); // 每個和弦後 1 秒穩定期後才計分
    if (tr && st.chord) { tot++; if (st.chord.id === tr.id) ok++; }
  }
  const acc = ok / tot;
  console.log(`${name}: 準確率 ${(acc * 100).toFixed(1)}% (${ok}/${tot})  調性=${last.key.name}${last.key.auto ? '(自動)' : '(鎖定)'}  末幀和弦=${last.chord && last.chord.name} ${last.chord && last.chord.roman}`);
  console.log('  最近轉移:', last.history.slice(-6).map(h => h.name + '/' + h.roman).join(' → '), ' 預測:', last.next.map(n => n.name + ' ' + (n.p * 100 | 0) + '%').join(', '));
  let pass = acc >= 0.85; if (expectKey && !(last.key.name === expectKey)) { pass = false; console.log('  ✗ 調性預期', expectKey); }
  console.log(pass ? '  PASS' : '  FAIL'); return pass;
}
const G = 7, D = 2, E = 4, C = 0, A = 9, F = 5, B = 11;
let allOk = true;
allOk = run('G 調 I-V-vi-IV (鎖定 G)', [[G, 'maj'], [D, 'maj'], [E, 'min'], [C, 'maj']], 4, { tonic: G, mode: 'major' }) && allOk;
allOk = run('G 調 I-V-vi-IV (自動調性)', [[G, 'maj'], [D, 'maj'], [E, 'min'], [C, 'maj']], 6, null, 'G major') && allOk;
allOk = run('C 調 I-vi-IV-V (鎖定 C)', [[C, 'maj'], [A, 'min'], [F, 'maj'], [G, 'maj']], 4, { tonic: C, mode: 'major' }) && allOk;
allOk = run('A 小調 i-VI... (鎖定 Am=C 音階)', [[A, 'min'], [F, 'maj'], [C, 'maj'], [G, 'maj']], 4, { tonic: A, mode: 'minor' }) && allOk;
// 換曲：第一首 G 調進行 → 1.5 秒無聲 → 第二首 C 調進行；無聲後不得殘留上一首和弦與學到的進行
(function () {
  const s1 = synth([[G, 'maj'], [D, 'maj'], [E, 'min'], [C, 'maj']], 2, 3, 0.04).buf;
  const s2 = synth([[C, 'maj'], [A, 'min'], [F, 'maj'], [G, 'maj']], 2, 3, 0.04);
  const gap = new Float32Array(Math.floor(5 * sr)), buf = new Float32Array(s1.length + gap.length + s2.buf.length);
  buf.set(s1); buf.set(gap, s1.length); buf.set(s2.buf, s1.length + gap.length);
  const eng = new Engine({ sampleRate: sr, fftSize: N, hopSec: hop }); let ok = true, ok2 = 0, tot2 = 0, sawStale = false;
  const t2start = (s1.length + gap.length) / sr;
  for (let t = N / sr; t < buf.length / sr; t += hop) {
    const end = Math.floor(t * sr), st = eng.processFrame(buf.subarray(end - N, end));
    const tc = t - N / sr / 2;
    if (tc > s1.length / sr + 4.4 && tc < t2start - 0.1 && st.chord) { ok = false; }                 // 無聲 >4 秒後應已完全清空
    if (tc > t2start + 0.3 && tc < t2start + 1.0 && st.chord && st.chord.id === '7:maj') sawStale = true; // 第二首開頭不該出現上一首的 G
    const tr = s2.truth.find(q => tc - t2start >= q.t0 + 1.0 && tc - t2start < q.t1);
    if (tr && st.chord) { tot2++; if (st.chord.id === tr.id) ok2++; }
  }
  const pass = ok && !sawStale && ok2 / tot2 >= 0.85;
  console.log(`換曲測試: 無聲後清空=${ok} 殘留上一首=${sawStale} 第二首準確率=${(ok2 / tot2 * 100).toFixed(1)}% → ${pass ? 'PASS' : 'FAIL'}`);
  allOk = allOk && pass;
})();
// 同一首歌中間 1.2 秒空檔（樂句間/尾奏）：不得出現「沒有和弦」(偵測中)，空檔後仍須正確
(function () {
  const a = synth([[G, 'maj'], [D, 'maj'], [E, 'min'], [C, 'maj']], 2, 2, 0.04), b = synth([[G, 'maj'], [D, 'maj'], [E, 'min'], [C, 'maj']], 2, 1, 0.04);
  const gap = new Float32Array(Math.floor(1.2 * sr)), buf = new Float32Array(a.buf.length + gap.length + b.buf.length);
  buf.set(a.buf); buf.set(gap, a.buf.length); buf.set(b.buf, a.buf.length + gap.length);
  const eng = new Engine({ sampleRate: sr, fftSize: N, hopSec: hop }); let established = false, nulls = 0, ok = 0, tot = 0;
  const t2 = (a.buf.length + gap.length) / sr;
  for (let t = N / sr; t < buf.length / sr; t += hop) {
    const end = Math.floor(t * sr), st = eng.processFrame(buf.subarray(end - N, end)), tc = t - N / sr / 2;
    if (st.chord) established = true; else if (established) nulls++;
    const tr = b.truth.find(q => tc - t2 >= q.t0 + 1.0 && tc - t2 < q.t1);
    if (tr && st.chord) { tot++; if (st.chord.id === tr.id) ok++; }
  }
  const pass = nulls === 0 && ok / tot >= 0.85;
  console.log(`樂句空檔測試: 出現無和弦幀數=${nulls} 空檔後準確率=${(ok / tot * 100).toFixed(1)}% → ${pass ? 'PASS' : 'FAIL'}`);
  allOk = allOk && pass;
})();
// MIDI 輸入（你彈、AI 跟）：伴奏只看引擎的和弦，所以按下的音必須立刻、正確地變成和弦；
// 旋律手的音、單音經過音、放開琴鍵都不得換掉和弦（否則 bass 會跟著亂跳）
(function () {
  const eng = new Engine({ confirmFrames: 1, margin: 0, warmFrames: 0 });
  const fails = [];
  const expect = (label, st, id) => { if (!st.chord || st.chord.id !== id) fails.push(`${label}: 得到 ${st.chord && st.chord.id}，預期 ${id}`); };
  expect('C 原位 C3 E3 G3', eng.processNotes([48, 52, 55], [72]), '0:maj');
  expect('Am 只按 A C E', eng.processNotes([45, 48, 52], [76]), '9:min');
  expect('F/A 第一轉位（低音 A）仍是 F', eng.processNotes([45, 48, 53], [77]), '5:maj');
  expect('G7 = G B D F → G', eng.processNotes([43, 47, 50, 53], [74]), '7:maj');
  expect('Am7 低音 A（不是 C6）', eng.processNotes([45, 48, 52, 55], []), '9:min');
  expect('放開琴鍵 → 沿用 Am', eng.processNotes([], []), '9:min');
  expect('左手只剩單音 D → 沿用 Am', eng.processNotes([50], [74]), '9:min');
  expect('右手旋律 B D F# 不影響左手 C', eng.processNotes([48, 52, 55], [71, 74, 78]), '0:maj');
  for (let i = 0; i < 6; i++) [[48, 52, 55], [45, 48, 52], [41, 45, 48], [43, 47, 50]].forEach(n => eng.processNotes(n, [72, 76, 79]));
  const st = eng.state();
  if (st.key.name !== 'C major') fails.push('I-vi-IV-V 六輪後調性應為 C major，得到 ' + st.key.name);
  if (!st.next.length || st.next[0].name !== 'C') fails.push('G 之後最可能的下一和弦應為 C，得到 ' + (st.next[0] && st.next[0].name));
  // 「全部琴鍵」模式＝左手單音 bass + 右手三和弦（We Wish You a Merry Christmas：C F D G E7 Am）。
  // 只看左手時左手只有一個音，會一直沿用舊和弦（使用者回報 G 被判成 F）
  const all = new Engine({ confirmFrames: 1, margin: 0, warmFrames: 0 });
  [['C', [48, 64, 67, 72], '0:maj'], ['F', [41, 65, 69, 72], '5:maj'], ['D', [50, 66, 69, 74], '2:maj'],
   ['G', [55, 67, 71, 74], '7:maj'], ['E7', [52, 64, 68, 71, 74], '4:maj'], ['Am', [45, 64, 69, 72], '9:min'],
   ['F/A（左手 A）', [45, 65, 69, 72], '5:maj']].forEach(([lab, notes, id]) => expect('全部琴鍵 ' + lab, all.processNotes(notes, []), id));
  const pass = !fails.length;
  console.log(`MIDI 輸入測試:${pass ? 'PASS' : 'FAIL\n  ' + fails.join('\n  ')}`);
  allOk = allOk && pass;
})();
// 全鍵盤和弦記憶：伴奏要能跟「鋼琴曲」和「左手和弦 + 右手旋律」兩種彈法。
// 只看按住的鍵時，Alberti／分解和弦每一刻只有 1 個音 → 永遠判不出來；經過音、踏板也會讓 bass 亂跳。
(function () {
  const Mem = Engine.NoteMemory, fails = [];
  // events: [t, 'on'|'off'|'pedal', midi|bool]；evalAt：在這些時間點取和弦
  function run(events, evalAt, split) {
    const eng = new Engine({ confirmFrames: 1, margin: 0.03, warmFrames: 0 }), mem = new Mem({ tau: 0.5 }), out = {};
    const ts = [...new Set(events.map(e => e[0]).concat(evalAt))].sort((a, b) => a - b);
    for (const t of ts) {
      events.filter(e => e[0] === t).forEach(([, k, v]) => k === 'on' ? mem.noteOn(v, t) : k === 'off' ? mem.noteOff(v, t) : mem.pedal(v, t));
      const w = mem.weights(t, split);
      const st = eng.processWeighted(w.chroma, w.bassPc, w.melody, t);
      if (evalAt.includes(t)) out[t] = st.chord && st.chord.id;
    }
    return out;
  }
  const seq = (notes, t0, step, gate) => notes.flatMap((m, i) => [[+(t0 + i * step).toFixed(3), 'on', m], [+(t0 + i * step + gate).toFixed(3), 'off', m]]);
  // 1. Alberti（C3 G3 E3 G3 → F2 C3 A2 C3），右手長音旋律；每個音 0.15 s、斷奏
  let ev = seq([48, 55, 52, 55, 48, 55, 52, 55], 0, 0.15, 0.13).concat(seq([41, 48, 45, 48, 41, 48, 45, 48], 1.2, 0.15, 0.13))
    .concat([[0, 'on', 76], [1.15, 'off', 76], [1.2, 'on', 77], [2.35, 'off', 77]]);
  let r = run(ev, [1.05, 2.3]);
  if (r[1.05] !== '0:maj') fails.push('Alberti C 段應為 C，得到 ' + r[1.05]);
  if (r[2.3] !== '5:maj') fails.push('Alberti F 段應為 F，得到 ' + r[2.3]);
  // 2. 左手按住 Am，右手旋律 C5 → D5（短經過音）→ E5 → F5（短）→ E5：和弦不能被經過音帶走
  ev = [[0, 'on', 45], [0, 'on', 48], [0, 'on', 52], [2, 'off', 45], [2, 'off', 48], [2, 'off', 52]]
    .concat(seq([72, 74, 76, 77, 76], 0.1, 0.3, 0.1));
  r = run(ev, [0.45, 0.75, 1.05, 1.35]);
  Object.entries(r).forEach(([t, id]) => { if (id !== '9:min') fails.push(`左手 Am + 右手經過音 t=${t} 應為 Am，得到 ${id}`); });
  // 3. 踏板沒放就換和弦（C → F）：舊音還在響，新和弦的低音要勝出
  ev = [[0, 'pedal', true], [0, 'on', 48], [0, 'on', 64], [0, 'on', 67], [0.5, 'off', 48], [0.5, 'off', 64], [0.5, 'off', 67],
    [1.0, 'on', 41], [1.0, 'on', 65], [1.0, 'on', 69], [1.0, 'on', 72]];
  r = run(ev, [0.9, 1.05]);
  if (r[0.9] !== '0:maj') fails.push('踏板延音中仍應為 C，得到 ' + r[0.9]);
  if (r[1.05] !== '5:maj') fails.push('踏板未放換到 F 應為 F，得到 ' + r[1.05]);
  // 4. 只看左手模式：右手旋律 B D F#（G 和弦音以外）不影響左手按住的 C
  ev = [[0, 'on', 48], [0, 'on', 52], [0, 'on', 55], [0.1, 'on', 71], [0.1, 'on', 74], [0.1, 'on', 78]];
  r = run(ev, [0.2], 60);
  if (r[0.2] !== '0:maj') fails.push('只看左手：應為 C，得到 ' + r[0.2]);
  const pass = !fails.length;
  console.log(`全鍵盤和弦記憶測試: ${pass ? 'PASS' : 'FAIL\n  ' + fails.join('\n  ')}`);
  allOk = allOk && pass;
})();
// 七和弦（MIDI 模式 sevenths:true）：按了七音才是七和弦；只按三和弦仍是三和弦；
// 旋律頂音剛好是七音（權重減半）時不得把三和弦變七和弦；級數維持三和弦層級，預測照常
(function () {
  const fails = [], eng = new Engine({ confirmFrames: 1, margin: 0.03, warmFrames: 0, sevenths: true });
  eng.setKey({ tonic: 0, mode: 'major' });
  const expect = (label, notes, name) => {
    const st = eng.processNotes(notes, []);
    if (!st.chord || st.chord.name !== name) fails.push(`${label}: 得到 ${st.chord && st.chord.name}，預期 ${name}`);
    return st;
  };
  expect('C E G 仍是 C', [48, 52, 55], 'C');
  expect('C E G B', [48, 52, 55, 59], 'Cmaj7');
  expect('D F A C', [50, 53, 57, 60], 'Dm7');
  expect('A C E G（不是 C6）', [45, 48, 52, 55], 'Am7');
  expect('B D F A', [47, 50, 53, 57], 'Bm7b5');
  expect('B D F A♭', [47, 50, 53, 56], 'Bdim7');
  expect('E7 = E G♯ B D（左手 E + 右手）', [52, 64, 68, 71, 74], 'E7');
  const st = expect('G B D F', [43, 47, 50, 53], 'G7');
  if (st.chord.roman !== 'V') fails.push('G7 的級數（三和弦層級）應為 V，得到 ' + st.chord.roman);
  if (!st.next.length || st.next[0].name !== 'C') fails.push('G7 之後最可能應為 C，得到 ' + (st.next[0] && st.next[0].name));
  // 旋律頂音 B（權重減半）在 C 和弦上：仍判 C
  const mem = new Engine.NoteMemory(), e2 = new Engine({ confirmFrames: 1, margin: 0.03, warmFrames: 0, sevenths: true });
  [48, 52, 55, 71].forEach(m => mem.noteOn(m, 0));
  const w = mem.weights(0.05), s2 = e2.processWeighted(w.chroma, w.bassPc, w.melody, 0.05);
  if (!s2.chord || s2.chord.name !== 'C') fails.push('C 和弦 + 旋律頂音 B 應仍為 C，得到 ' + (s2.chord && s2.chord.name));
  // 分解和弦的七和弦：七音只出現在 4 個音裡的一個，要能判出來；換和弦時上一個和弦剛彈的音不得變成假七音
  function trace(events, end) {
    const e3 = new Engine({ confirmFrames: 1, margin: 0.03, warmFrames: 0, sevenths: true }), m3 = new Engine.NoteMemory({ tau: 0.5 });
    events.sort((a, b) => a[0] - b[0]); const seen = []; let last = null;
    for (let t = 0; t < end; t += 0.03) {
      events.filter(e => e[0] > t - 0.03 && e[0] <= t).forEach(e => e[1] ? m3.noteOn(e[2], t) : m3.noteOff(e[2], t));
      const w = m3.weights(t), s = e3.processWeighted(w.chroma, w.bassPc, w.melody, t, w);
      last = s.chord && s.chord.name; if (last && !seen.includes(last)) seen.push(last);
    }
    return { seen, last };
  }
  const seq = (ns, t0) => ns.flatMap((m, i) => [[t0 + i * 0.15, 1, m], [t0 + i * 0.15 + 0.13, 0, m]]);
  let tr = trace(seq([50, 57, 53, 60], 0).concat(seq([43, 50, 47, 53], 0.6), seq([48, 55, 52, 59], 1.2)), 1.75);
  ['Dm7', 'G7', 'Cmaj7'].forEach(n => { if (!tr.seen.includes(n)) fails.push('Alberti ii-V-I 應出現 ' + n + '，出現 ' + tr.seen.join(' ')); });
  if (tr.last !== 'Cmaj7') fails.push('Alberti ii-V-I 結尾應為 Cmaj7，得到 ' + tr.last);
  tr = trace(seq([48, 55, 52, 55], 0).concat(seq([45, 52, 48, 52], 0.6)), 1.15);
  if (tr.seen.includes('Am7')) fails.push('C → Am（Alberti）不得出現假 Am7：' + tr.seen.join(' '));
  // 使用者回報：左手按住 5-7-1-3（G3 B3 C4 E4 = Cmaj7），右手彈 2 跳成 G、彈 3 跳成 C。
  // 左手和弦音全部按著時和聲沒變，右手（不論離左手遠近、放開與否）都不得換掉和弦；左手真的換和弦時仍要跟上
  function held(steps) {   // steps: [t, [on...], [off...]]，回傳每步之後的和弦名
    const e4 = new Engine({ confirmFrames: 1, margin: 0.03, warmFrames: 0, sevenths: true }), m4 = new Engine.NoteMemory({ tau: 0.48 });
    return steps.map(([t, ons, offs]) => {
      (offs || []).forEach(n => m4.noteOff(n, t)); (ons || []).forEach(n => m4.noteOn(n, t));
      const w = m4.weights(t + 0.03), s = e4.processWeighted(w.chroma, w.bassPc, w.melody, t + 0.03, w);
      return s.chord && s.chord.name;
    });
  }
  const LH = [55, 59, 60, 64];
  [['R:2 D5', [74]], ['R:3 E5', [76]], ['R:2 D4（貼著左手）', [62]], ['R:2+R:4 D5 F5', [74, 77]]].forEach(([lab, rh]) => {
    const r4 = held([[0, LH], [0.5, rh]]);
    if (r4[1] !== 'Cmaj7') fails.push(`左手按住 5713 + ${lab} 應維持 Cmaj7，得到 ${r4[1]}`);
  });
  let r5 = held([[0, LH], [0.5, [74]], [0.9, [], [74]], [1.0, [76]]]);
  if (r5.some(n => n !== 'Cmaj7')) fails.push('左手按住 5713，右手 2 放開再彈 3，應全程 Cmaj7：' + r5.join(' '));
  r5 = held([[0, [48, 52, 55]], [0.5, [59]]]);
  if (r5[1] !== 'Cmaj7') fails.push('按住 C 再加 B（同根升級）應為 Cmaj7，得到 ' + r5[1]);
  r5 = held([[0, LH], [1.0, [57, 60, 64, 67], LH]]);
  if (r5[1] !== 'Am7') fails.push('左手從 Cmaj7 換成 A C E G 應為 Am7，得到 ' + r5[1]);
  // 使用者回報：彈 5-7-3（G3 B3 E4）顯示 Em 又馬上變 G —— 頂端的 E4 只比 B3 高四度，是和弦音（Em/G），不能當旋律減半
  [[[55, 59, 64], 'Em', 'G3 B3 E4'], [[43, 47, 52], 'Em', 'G2 B2 E3'], [[48, 52, 55, 60], 'C', 'C3 E3 G3 C4（八度）']].forEach(([ns, want, lab]) => {
    const r6 = held([[0, ns]]);
    if (r6[0] !== want) fails.push(`${lab} 應為 ${want}，得到 ${r6[0]}`);
  });
  const pass = !fails.length;
  console.log(`七和弦測試:${pass ? 'PASS' : 'FAIL\n  ' + fails.join('\n  ')}`);
  allOk = allOk && pass;
})();
// 使用者回報：左手彈分解和弦時和弦會跳（C-G-E-G 的 C 放開淡出後，剩下的 E G 被判成 Em、低音變 G；
// G 的 B D → Bdim；換和弦時第一個新音和淡出的舊音湊成 Am7 / Dm）。伴奏 bass 跟著亂跳，聽起來像彈錯。
// 照網頁的判斷節奏（每個音後 30 ms、之後每 120 ms）模擬：每種彈法、速度、斷奏／圓滑都只能出現實際的和弦，
// 換和弦最多晚一個音；同時確認右手旋律經過音、換成被包含的和弦（Cmaj7 → Em）、區塊和弦仍正確
(function () {
  const fails = [];
  function ui(events, end) {
    const eng = new Engine({ confirmFrames: 1, margin: 0.03, warmFrames: 0, sevenths: true }), mem = new Engine.NoteMemory();
    events.sort((a, b) => a[0] - b[0]);
    const evals = new Set(); events.forEach(e => evals.add(+(e[0] + 0.03).toFixed(3)));
    for (let t = 0; t < end; t += 0.12) evals.add(+t.toFixed(3));
    const all = [...events.map(e => ({ t: e[0], e })), ...[...evals].map(t => ({ t }))].sort((a, b) => a.t - b.t || (a.e ? -1 : 1));
    const tr = []; let last = null;
    for (const x of all) {
      if (x.e) { x.e[1] ? mem.noteOn(x.e[2], x.t) : mem.noteOff(x.e[2], x.t); continue; }
      const w = mem.weights(x.t), s = eng.processWeighted(w.chroma, w.bassPc, w.melody, x.t, w), n = s.chord && s.chord.name;
      if (n !== last) { tr.push({ t: x.t, n }); last = n; }
    }
    return tr;
  }
  const fig = (ns, t0, step, gate, reps) => { const o = []; for (let r = 0; r < reps; r++) ns.forEach((m, i) => { const t = +(t0 + (r * ns.length + i) * step).toFixed(3); o.push([t, 1, m], [+(t + gate).toFixed(3), 0, m]); }); return o; };
  const roots = { C: [48, 55, 64], Am: [45, 52, 60], F: [41, 48, 57], G: [43, 50, 59] }, prog = ['C', 'Am', 'F', 'G', 'C'];
  const pats = { 'Alberti 1-5-3-5': c => [c[0], c[1], c[2] - 12, c[1]], '1-5-10': c => [c[0], c[1], c[2]],
    '1-5-8-10': c => [c[0], c[1], c[0] + 12, c[2]], '1-5-8-10-8-5': c => [c[0], c[1], c[0] + 12, c[2], c[0] + 12, c[1]] };
  for (const [pn, pf] of Object.entries(pats)) for (const step of [0.12, 0.2, 0.3, 0.45]) for (const leg of [0.9, 0.5]) {
    let ev = [], t0 = 0; const starts = [];
    for (const n of prog) { const ns = pf(roots[n]), reps = Math.max(1, Math.round(1.6 / (step * ns.length))); starts.push(t0); ev = ev.concat(fig(ns, t0, step, step * leg, reps)); t0 += reps * ns.length * step; }
    const tr = ui(ev, t0 + 0.3), names = tr.map(x => x.n);
    if (names.join(' ') !== prog.join(' ')) { fails.push(`${pn} ${step}s ${leg === 0.9 ? '圓滑' : '斷奏'}: ${names.join(' ')}`); continue; }
    tr.forEach((x, i) => { if (x.t - starts[i] > step + 0.05) fails.push(`${pn} ${step}s: ${x.n} 晚了 ${(x.t - starts[i]).toFixed(2)} s（超過一個音）`); });
  }
  const names = ev => ui(ev, 4).map(x => x.n).join(' ');
  let r = names(fig([48, 55, 52, 55], 0, 0.2, 0.18, 3).concat(fig([72, 74, 76, 77, 76, 74], 0, 0.3, 0.28, 1)));
  if (r !== 'C') fails.push('左手 C Alberti + 右手旋律 C D E F E D 應全程 C，得到 ' + r);
  r = names(fig([48, 55, 59, 64], 0, 0.2, 0.18, 2).concat(fig([52, 55, 59, 64], 1.6, 0.2, 0.18, 2)));
  if (r !== 'C Cmaj7 Em') fails.push('Cmaj7 分解 → E G B E 分解（同音區）應換到 Em，得到 ' + r);
  r = names(fig([48, 55, 52, 55], 0, 0.2, 0.18, 2).concat([[1.6, 1, 45], [1.6, 1, 48], [1.61, 1, 52], [1.62, 1, 55], [2.5, 0, 45], [2.5, 0, 48], [2.5, 0, 52], [2.5, 0, 55]]));
  if (!/^C Am(7)?( Am7)?$/.test(r) || !r.endsWith('Am7')) fails.push('C 分解 → A C E G 一起按應換到 Am7，得到 ' + r);
  // 轉位低音：只有「單獨彈的低音」（左手一個低音、和上面的音隔五度以上）才讓 bass 彈它（C/E 彈 E）。
  // 使用者回報：左手為了聲部進行彈的密集轉位（E2 G2 C3、G3 B3 C4 E4），bass 跟著最低音聽起來不和諧 → 照彈根音。
  // 低音取這個和弦開始時彈的最低音：原位分解和弦的根音淡出後，最低的變成 E / G，不能因此變轉位
  const inv = (ev, end) => { const eng = new Engine({ confirmFrames: 1, margin: 0.03, warmFrames: 0, sevenths: true }), mem = new Engine.NoteMemory(), seen = [];
    ev.sort((a, b) => a[0] - b[0]); let k = 0;
    for (let t = 0; t < end; t += 0.03) { while (k < ev.length && ev[k][0] <= t) { const e = ev[k++]; e[1] ? mem.noteOn(e[2], e[0]) : mem.noteOff(e[2], e[0]); }
      const w = mem.weights(t), s = eng.processWeighted(w.chroma, w.bassPc, w.melody, t, w);
      if (s.chord) { const lab = s.chord.name + (s.invBass >= 0 ? '/' + Engine.noteName(s.invBass) : ''); if (seen[seen.length - 1] !== lab) seen.push(lab); } }
    return seen.join(' '); };
  const blk = (ns, t0, t1) => ns.flatMap(m => [[t0, 1, m], [t1, 0, m]]);
  [[blk([40, 60, 64, 67], 0, 1), 'C/E', '左手 E2 + 右手 C4 E4 G4'], [blk([43, 60, 64, 67], 0, 1), 'C/G', '左手 G2 + 右手 C 和弦'],
   [blk([40, 52, 60, 67], 0, 1), 'C/E', '左手 E2 E3 八度 + 右手 C4 G4'], [blk([36, 57, 60, 64], 0, 1), 'Am/C', '左手 C2 + 右手 Am'],
   [blk([36, 64, 67, 72], 0, 1), 'C', '左手 C2 + 右手 E G C（原位）'],
   [blk([40, 43, 48], 0, 1), 'C', '左手密集轉位 E2 G2 C3（聲部進行）'], [blk([55, 59, 60, 64], 0, 1), 'Cmaj7', '左手 G3 B3 C4 E4（5713）'],
   [fig([48, 55, 52, 55], 0, 0.2, 0.18, 4), 'C', 'C 原位 Alberti（根音淡出不能變轉位）'], [fig([40, 48, 43, 48], 0, 0.2, 0.18, 4), 'C', 'E2 C3 G2 C3 分解（密集）'],
   [blk([36, 60, 64, 67], 0, 1).concat(blk([40, 60, 64, 67], 1, 2)), 'C C/E', '左手 C2 → E2，右手按住 C 和弦'],
   [blk([40, 60, 64, 67], 0, 1).concat(blk([36, 60, 64, 67], 1, 2)), 'C/E C', '左手 E2 → C2']].forEach(([ev, want, lab]) => {
    const got = inv(ev, 2.5); if (got !== want) fails.push(`${lab} 應為 ${want}，得到 ${got}`); });
  const pass = !fails.length;
  console.log(`分解和弦不跳動測試: ${pass ? 'PASS' : 'FAIL\n  ' + fails.join('\n  ')}`);
  allOk = allOk && pass;
})();
process.exit(allOk ? 0 : 1);
