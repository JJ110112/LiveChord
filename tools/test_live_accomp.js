// node tools/test_live_accomp.js — 伴奏速度跟隨（拍點鎖相）模擬測試，假時鐘、不發聲
// 為什麼重要：使用者會自己放慢、加快（rubato），伴奏若死守 BPM 就會跟他打架；
// 但旋律的反拍、16 分音符不能把速度帶走，否則伴奏會越彈越亂
global.window = {};
require('../frontend/js/live/live-accomp.js');
const LiveAccomp = window.LiveAccomp;

function sim({ bpm0 = 100, userBeatAt, nBeats = 24, extra = [], follow = true }) {
  const ctx = { currentTime: 0, outputLatency: 0.02 };
  const a = new LiveAccomp(() => ({ root: 0, q: 'maj' }));
  a.ctx = ctx; ['_bass', '_kick', '_snare', '_hat'].forEach(k => { a[k] = () => {}; });
  a.setBpm(bpm0); a.setFollow(follow);
  a.running = true; a.step = 0; a.nextTime = 0; a.beatTimes = [];
  // 使用者聽到伴奏第 1 拍（0 + 輸出延遲）時開始，之後照自己的速度彈；extra = 額外的非拍點音（相對秒數）
  const onsets = [];
  for (let k = 0; k < nBeats; k++) onsets.push({ t: ctx.outputLatency + userBeatAt(k), beat: k });
  extra.forEach(t => onsets.push({ t: ctx.outputLatency + t }));
  onsets.sort((x, y) => x.t - y.t);
  const end = onsets[onsets.length - 1].t + 0.05, errs = [];
  let i = 0;
  for (let t = 0; t <= end; t += 0.005) {
    ctx.currentTime = t;
    a._schedule();
    while (i < onsets.length && onsets[i].t <= t) {
      a.touch();   // 介面每個 note-on 都會呼叫
      const e = a.onUserOnset(onsets[i].t);
      if (onsets[i].beat !== undefined) errs.push(e);
      i++;
    }
  }
  return { bpm: a.bpm, lastErrs: errs.slice(-4) };
}

const fails = [], near = (x, y, tol) => Math.abs(x - y) <= tol;
const steady = bpm => k => k * 60 / bpm;
// 1. 使用者比設定慢（100 → 90）：收斂到 90，最後幾拍誤差 < 25 ms
let r = sim({ bpm0: 100, userBeatAt: steady(90) });
if (!near(r.bpm, 90, 90 * 0.03)) fails.push(`穩定 90：伴奏 ${r.bpm.toFixed(1)} BPM`);
if (r.lastErrs.some(e => e === undefined || Math.abs(e) > 0.025)) fails.push('穩定 90：最後幾拍誤差 ' + r.lastErrs.map(e => e && (e * 1000).toFixed(0)).join(','));
// 2. 比設定快（100 → 112）
r = sim({ bpm0: 100, userBeatAt: steady(112) });
if (!near(r.bpm, 112, 112 * 0.03)) fails.push(`穩定 112：伴奏 ${r.bpm.toFixed(1)} BPM`);
// 3. 漸慢 100 → 80（rubato / 樂句結尾）：跟得上，沒有脫鎖
const rit = k => { let t = 0; for (let j = 0; j < k; j++) t += 60 / (100 - 20 * j / 23); return t; };
r = sim({ bpm0: 100, userBeatAt: rit });
if (!near(r.bpm, 80, 80 * 0.05)) fails.push(`漸慢到 80：伴奏 ${r.bpm.toFixed(1)} BPM`);
if (r.lastErrs.some(e => e === undefined)) fails.push('漸慢：脫鎖（最後幾拍不在視窗內）');
else if (r.lastErrs.reduce((s, e) => s + Math.abs(e), 0) / r.lastErrs.length > 0.035)
  fails.push('漸慢：伴奏平均落後 ' + (r.lastErrs.reduce((s, e) => s + Math.abs(e), 0) / r.lastErrs.length * 1000).toFixed(0) + ' ms（> 35 ms 聽得出來）');
// 3b. 人手誤差（100 BPM、每拍 ±12 ms）：速度不能漂
r = sim({ bpm0: 100, userBeatAt: k => k * 0.6 + Math.sin(k * 2.3) * 0.012 });
if (!near(r.bpm, 100, 1.5)) fails.push(`人手誤差 ±12 ms：伴奏漂到 ${r.bpm.toFixed(1)} BPM`);
// 4. 速度正確、旋律有反拍八分和 16 分音符：速度不能被帶走
const P = 0.6, ex = [];
for (let k = 0; k < 24; k++) ex.push(k * P + P / 2, k * P + P * 0.25, k * P + P * 0.75);
r = sim({ bpm0: 100, userBeatAt: steady(100), extra: ex });
if (!near(r.bpm, 100, 2)) fails.push(`有反拍／16 分音：伴奏漂到 ${r.bpm.toFixed(1)} BPM`);
// 5. 只彈反拍（切分），沒有正拍：不得改速度
r = sim({ bpm0: 100, userBeatAt: k => k * P + P / 2 });
if (!near(r.bpm, 100, 0.5)) fails.push(`只彈反拍：伴奏變成 ${r.bpm.toFixed(1)} BPM`);
// 6. 關閉跟隨：維持設定
r = sim({ bpm0: 100, userBeatAt: steady(90), follow: false });
if (r.bpm !== 100) fails.push(`關閉跟隨仍改速度：${r.bpm}`);

// 自動暫停：使用者停了，伴奏不能一直跑下去；但按住結尾長音不算停；再彈要從第 1 拍重來
(function () {
  function mk() {
    const ctx = { currentTime: 0, outputLatency: 0.02 }, a = new LiveAccomp(() => ({ root: 0, q: 'maj' }));
    a.ctx = ctx; ['_bass', '_kick', '_snare', '_hat'].forEach(k => { a[k] = () => {}; });
    global.setInterval = () => 1; global.clearInterval = () => {};
    a.setBpm(120); a.armed = true; a.onChordChange();        // 按下第一個和弦 → 開始（_go）
    return { a, ctx };
  }
  const run = (a, ctx, from, to, each) => { for (let t = from; t <= to; t += 0.01) { ctx.currentTime = t; if (each) each(t); if (a.running) a._schedule(); } };
  // 1. 彈 2 秒後放開所有鍵：120 BPM 一小節 = 2 s，約 4 s 時要停；停之後不再排任何拍子
  let { a, ctx } = mk(), pausedAt = null; a.onPause = () => { pausedAt = ctx.currentTime; };
  run(a, ctx, 0, 6, t => { if (t < 2) a.touch(); });
  if (pausedAt === null) fails.push('放開所有鍵 4 秒後伴奏仍在跑');
  else if (pausedAt < 3.9 || pausedAt > 4.2) fails.push(`停的時間不對：${pausedAt.toFixed(2)} s（預期約 4.0 s）`);
  const beatsAfter = a.beatTimes.filter(b => b > (pausedAt || 0) + 0.15).length;
  if (beatsAfter) fails.push(`暫停後還排了 ${beatsAfter} 拍`);
  if (!a.armed || !a.paused) fails.push('暫停後應回到待命（armed）');
  // 2. 再按鍵 → 從第 1 拍重新開始
  ctx.currentTime = 6.5; a.touch(); a.onChordChange();
  if (!a.running || a.step > 1) fails.push('暫停後再彈沒有從第 1 拍重新開始');
  // 3. 按住結尾長音 6 秒（介面每 120 ms touch 一次）：不能停
  ({ a, ctx } = mk()); pausedAt = null; a.onPause = () => { pausedAt = ctx.currentTime; };
  run(a, ctx, 0, 6, t => { if (Math.round(t * 100) % 12 === 0) a.touch(); });
  if (pausedAt !== null) fails.push(`按住長音時伴奏在 ${pausedAt.toFixed(2)} s 停了`);
})();
// 使用者要求：轉位和弦時 bass 彈最低音（C/E 彈 E）。根音位置改彈轉位低音、放在根音之上（E2，不掉到 E1），
// 五度等其他音照舊；原位照彈根音；換轉位（C → C/E）時已排好的 bass 要改掉，不能先響一聲 C
(function () {
  const a = new LiveAccomp(() => null), C = { root: 0, q: 'maj', bass: -1 }, CE = { root: 0, q: 'maj', bass: 4 }, CG = { root: 0, q: 'maj', bass: 7 };
  const exp = (c, d, want, lab) => { const m = a._bassMidi(c, d); if (m !== want) fails.push(`${lab} ${d} 應為 MIDI ${want}，得到 ${m}`); };
  exp(C, 'R', 36, 'C 原位'); exp(C, '5', 43, 'C 原位');
  exp(CE, 'R', 40, 'C/E'); exp(CE, '8', 52, 'C/E'); exp(CE, '5', 43, 'C/E');
  exp(CG, 'R', 43, 'C/G');
  exp({ root: 9, q: 'min', bass: 0 }, 'R', 36, 'Am/C');
  let cur = C; const played = [];
  const b = new LiveAccomp(() => cur), ctx = { currentTime: 0, outputLatency: 0 };
  b.ctx = ctx; ['_kick', '_snare', '_hat'].forEach(k => { b[k] = () => {}; });
  b._bass = (m, t) => played.push({ m, t }); b._kill = () => {};
  b.setBpm(100); b.running = true; b.step = 0; b.nextTime = 0; b.lastActivity = 0;
  for (let t = 0; t < 1.0; t += 0.005) { ctx.currentTime = t; b.lastActivity = t; b._schedule(); }
  cur = CE; played.length = 0; b.onChordChange();
  for (let t = 1.0; t < 2.0; t += 0.005) { ctx.currentTime = t; b.lastActivity = t; b._schedule(); }
  const roots = played.filter(p => p.m === 36);
  if (roots.length) fails.push('換成 C/E 後還彈了 C2（MIDI 36）' + roots.length + ' 次');
  if (!played.some(p => p.m === 40)) fails.push('換成 C/E 後沒有彈 E2（MIDI 40）');
})();
// 使用者要求：伴奏用 AstroLab 本身的音色（MIDI 輸出）。要確認：
// - 送出的音跟瀏覽器合成時同一組音高，時間 = 排程時間 + 瀏覽器輸出延遲（才會跟瀏覽器的鼓對齊）
// - 換和弦時還沒送出的舊和弦音被取消；被取消的音不留下 note-off（否則會切掉下一個同音高的音）
// - 停止時每個送出的 note-on 都有 note-off（鍵盤不會卡音）
// - AstroLab 會把收到的音原樣傳回電腦：isEcho 要認出來，但使用者自己彈的音不能被濾掉
(function () {
  let T = 0; const realPerf = global.performance;
  Object.defineProperty(global, 'performance', { value: { now: () => T * 1000 }, configurable: true });
  const sent = [], port = { send: (b, at) => sent.push({ st: b[0] >> 4, note: b[1], vel: b[2], at: at / 1000, sentAt: T }) };
  let cur = { root: 0, q: 'maj', bass: -1 };
  const a = new LiveAccomp(() => cur), ctx = { currentTime: 0, outputLatency: 0.03 };
  a.ctx = ctx; ['_kick', '_snare', '_hat'].forEach(k => { a[k] = () => {}; });
  a.setMidiOut(port); a.setBpm(120); a.running = true; a.step = 0; a.nextTime = 0;
  const run = (t0, t1) => { for (let t = t0; t < t1; t += 0.025) { T = ctx.currentTime = t; a.lastActivity = t; a._schedule(); } };
  run(0, 1.0);
  const ons = sent.filter(x => x.st === 9);
  if (!ons.length) fails.push('MIDI 輸出：沒有送出任何 note-on');
  if (ons.some(x => ![36, 43, 48].includes(x.note))) fails.push('MIDI 輸出：C 和弦送出了 C/G 以外的音 ' + ons.map(x => x.note).join(','));
  if (ons.some(x => x.at - x.sentAt > 0.04 + 0.03 + 0.026)) fails.push('MIDI 輸出：有音提早超過 40 ms 送出，換和弦時取消不了');
  if (Math.abs(ons[0].at - 0.03) > 0.002) fails.push(`MIDI 輸出：第 1 拍應在 0.03 s（排程 0 + 輸出延遲），得到 ${ons[0].at.toFixed(3)}`);
  cur = { root: 0, q: 'maj', bass: 4 }; T = ctx.currentTime = 1.0; a.onChordChange();
  const n0 = sent.length; run(1.0, 2.0);
  if (sent.slice(n0).some(x => x.st === 9 && x.note === 36)) fails.push('MIDI 輸出：換成 C/E 後還送出 C2');
  // 每個 note-on 之後、下一個同音高 note-on 之前要有它的 note-off；不能有多出來的 note-off 落在別的音中間
  const byNote = {};
  sent.slice().sort((x, y) => x.at - y.at || (x.st === 8 ? -1 : 1)).forEach(x => (byNote[x.note] = byNote[x.note] || []).push(x));
  Object.entries(byNote).forEach(([n, list]) => { let on = false;
    list.forEach(x => { if (x.st === 9) { if (on) fails.push(`MIDI 輸出：音 ${n} 在 ${x.at.toFixed(2)} s 還沒放開就又按下`); on = true; }
      else { if (!on) fails.push(`MIDI 輸出：音 ${n} 在 ${x.at.toFixed(2)} s 多了一個 note-off`); on = false; } }); });
  T = ctx.currentTime = 2.0; a.stop();
  const onCnt = sent.filter(x => x.st === 9).length, offCnt = sent.filter(x => x.st === 8).length;
  if (onCnt !== offCnt) fails.push(`MIDI 輸出：停止後 note-on ${onCnt} 個、note-off ${offCnt} 個，鍵盤會卡音`);
  const last = sent.filter(x => x.st === 9).pop(); T = last.at + 0.005;
  if (!a.isEcho([0x90, last.note, last.vel])) fails.push('isEcho：鍵盤傳回的伴奏音沒被認出來');
  if (a.isEcho([0x90, last.note, last.vel === 64 ? 65 : 64])) fails.push('isEcho：使用者同音高、不同力度的音被誤濾');
  if (a.isEcho([0x90, 72, last.vel])) fails.push('isEcho：使用者彈的別的音被誤濾');
  T = last.at + 1; if (a.isEcho([0x90, last.note, last.vel])) fails.push('isEcho：1 秒後的同音被誤濾');
  Object.defineProperty(global, 'performance', { value: realPerf, configurable: true });
})();
// 使用者要求：鼓和 bass 音量可以分開調（mixer）。MIDI 輸出的 bass 用力度反映 bass 音量，推到 0 就不送；
// 超出範圍的值要夾住，不能把音量設成負的或爆音
(function () {
  let T = 0; const realPerf = global.performance;
  Object.defineProperty(global, 'performance', { value: { now: () => T * 1000 }, configurable: true });
  const run = mixBass => {
    const sent = [], a = new LiveAccomp(() => ({ root: 0, q: 'maj', bass: -1 })), ctx = { currentTime: 0, outputLatency: 0 };
    a.ctx = ctx; ['_kick', '_snare', '_hat'].forEach(k => { a[k] = () => {}; });
    a.setMidiOut({ send: b => { if (b[0] >> 4 === 9) sent.push(b[2]); } }); a.setMix('bass', mixBass);
    a.setBpm(120); a.running = true; a.step = 0; a.nextTime = 0;
    for (let t = 0; t < 1; t += 0.025) { T = ctx.currentTime = t; a.lastActivity = t; a._schedule(); }
    return sent;
  };
  const full = run(1), half = run(0.5), none = run(0);
  if (!full.length || !half.length) fails.push('mixer：bass 音量 > 0 時應送出 bass');
  else if (!(half[0] < full[0] * 0.6 && half[0] > full[0] * 0.4)) fails.push(`mixer：bass 音量一半時力度應約一半，得到 ${half[0]} / ${full[0]}`);
  if (none.length) fails.push('mixer：bass 推到 0 仍送出 ' + none.length + ' 個音');
  const a = new LiveAccomp(() => null);
  a.setMix('drum', -1); a.setMix('bass', 9); a.setMix('piano', 0.3);
  if (a.mix.drum !== 0 || a.mix.bass !== 1.5 || 'piano' in a.mix) fails.push('mixer：範圍外的值沒有夾在 0–1.5 ' + JSON.stringify(a.mix));
  Object.defineProperty(global, 'performance', { value: realPerf, configurable: true });
})();
console.log(fails.length ? 'FAIL\n  ' + fails.join('\n  ') : '速度跟隨＋自動暫停＋轉位低音＋MIDI 輸出＋mixer 測試: PASS');
process.exit(fails.length ? 1 : 0);
