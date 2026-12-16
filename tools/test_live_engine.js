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
process.exit(allOk ? 0 : 1);
