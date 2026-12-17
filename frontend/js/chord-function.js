/**
 * chord-function.js — what each chord does in the key (和弦功能著色).
 *
 * Every chord card is put in one of three groups so a player can see at a
 * glance which chords belong to the key and which lead somewhere else:
 *   主調和弦   diatonic, split by function: tonic / sub (subdominant) / dom
 *   五度圈和弦 secdom — a dominant chord that falls a fifth onto the next
 *              chord (V/vi, V/ii, chains III7→VI7→II7→V7), or its tritone
 *              substitute a half step above the next chord (subV/x)
 *   過渡/借用  pass — everything else outside the key: borrowed from the
 *              parallel key (♭VII, iv, ♭VI…), passing diminished chords,
 *              other chromatic chords
 *
 * Degrees count from the key's own tonic (A minor: A = i), unlike jianpu
 * numbers which count from the relative major's 1. Pure logic, no DOM;
 * runs in the browser (window.ChordFunction) and under Node for tests.
 */
(function (root) {
  "use strict";

  const PC = { C: 0, D: 2, E: 4, F: 5, G: 7, A: 9, B: 11 };

  function pitchClass(note) {
    const m = /^([A-G])([#b♯♭]?)/.exec(note || "");
    if (!m) return null;
    const acc = m[2] === "#" || m[2] === "♯" ? 1 : m[2] === "b" || m[2] === "♭" ? -1 : 0;
    return (PC[m[1]] + acc + 12) % 12;
  }

  // Quality family of a chord suffix. maj = major triad family (6, add9, maj7
  // too), dom = major triad + ♭7 (7, 9, 13, 7sus is sus), min, dim, hdim (ø),
  // dim7, aug, sus, power.
  function qualityOf(suffix) {
    const s = (suffix || "").replace(/^:/, "");
    if (/^(maj|M(?!in)|Δ)/.test(s)) return "maj";
    if (/^(m7b5|m7-5|min7b5|ø|hdim)/.test(s)) return "hdim";
    if (/^(dim7|°7|o7)/.test(s)) return "dim7";
    if (/^(dim|°|o(?![a-z]))/.test(s)) return "dim";
    if (/^(m(?!aj)|min|-)/.test(s)) return "min";
    if (/^(aug|\+)/.test(s)) return "aug";
    if (/^\d*sus/.test(s) || /^sus/.test(s)) return "sus";
    if (/^5$/.test(s)) return "power";
    if (/^(7|9|11|13)/.test(s)) return "dom";
    return "maj";
  }

  function parseChord(name) {
    const m = /^([A-G][#b♯♭]?)(.*?)(?:\/([A-G][#b♯♭]?))?$/.exec((name || "").trim());
    if (!m) return null;
    return { root: pitchClass(m[1]), q: qualityOf(m[2]) };
  }

  function parseKey(key) {
    const m = /^([A-G][#b♯♭]?)\s*(m(?!aj)|min|minor)?/i.exec((key || "C").trim());
    if (!m) return { tonic: 0, minor: false };
    return { tonic: pitchClass(m[1].charAt(0).toUpperCase() + m[1].slice(1)), minor: !!m[2] };
  }

  // Diatonic chord qualities per semitone degree. Minor keys take natural
  // minor plus the harmonic-minor V / V7 / vii° (the dominant of a minor key
  // is part of the key, not a borrowed chord). sus / power chords count as
  // the triad on their root when that root is in the scale.
  const DIATONIC = {
    major: { 0: ["maj"], 2: ["min"], 4: ["min"], 5: ["maj"], 7: ["maj", "dom"], 9: ["min"], 11: ["dim", "hdim"] },
    minor: { 0: ["min"], 2: ["dim", "hdim"], 3: ["maj"], 5: ["min"], 7: ["min", "maj", "dom"], 8: ["maj"], 10: ["maj", "dom"], 11: ["dim", "dim7"] },
  };
  // The triad a degree normally carries (target of a pending V/x).
  const DIATONIC_PRIMARY = {
    major: { 0: "maj", 2: "min", 4: "min", 5: "maj", 7: "maj", 9: "min", 11: "dim" },
    minor: { 0: "min", 2: "dim", 3: "maj", 5: "min", 7: "maj", 8: "maj", 10: "maj", 11: "dim" },
  };
  const FUNCTION = {
    major: { 0: "tonic", 4: "tonic", 9: "tonic", 2: "sub", 5: "sub", 7: "dom", 11: "dom" },
    minor: { 0: "tonic", 3: "tonic", 2: "sub", 5: "sub", 8: "sub", 7: "dom", 10: "dom", 11: "dom" },
  };
  // Borrowed from the parallel key: [degree, quality family].
  const BORROWED = {
    major: [[0, "min"], [2, "dim"], [2, "hdim"], [3, "maj"], [5, "min"], [7, "min"], [8, "maj"], [10, "maj"], [10, "dom"]],
    minor: [[0, "maj"], [2, "min"], [5, "maj"], [5, "dom"]],
  };
  const NAMES = {
    major: ["I", "♭II", "II", "♭III", "III", "IV", "♯IV", "V", "♭VI", "VI", "♭VII", "VII"],
    minor: ["I", "♭II", "II", "III", "♮III", "IV", "♯IV", "V", "VI", "♮VI", "♭VII", "VII"],
  };

  function inScale(deg, mode) { return Object.prototype.hasOwnProperty.call(DIATONIC[mode], deg); }

  function roman(deg, q, mode) {
    let r = NAMES[mode][deg];
    const lower = q === "min" || q === "dim" || q === "hdim" || q === "dim7";
    if (lower) r = r.replace(/[IV]+/, (s) => s.toLowerCase());
    if (q === "dim") r += "°";
    else if (q === "dim7") r += "°7";
    else if (q === "hdim") r += "ø";
    else if (q === "aug") r += "+";
    else if (q === "dom") r += "7";
    return r;
  }

  function isDiatonic(deg, q, mode) {
    if (!inScale(deg, mode)) return false;
    if (q === "sus" || q === "power") return true;
    return DIATONIC[mode][deg].indexOf(q) >= 0;
  }

  const DOMINANT_LIKE = { maj: 1, dom: 1, aug: 1 };

  /**
   * Classify a chord list.
   * @param {Array<{chord: string}>} chords  chord cards in time order
   * @param {(i: number) => string} keyAt    key in force at card i ("C", "Am")
   * @param {{openEnd?: boolean}} [opts]  openEnd: the last chord is still
   *   sounding and its successor unknown (live HUD). A dominant chord whose
   *   fifth-below lands on a chord of the key is then shown as a likely
   *   secondary dominant (tentative: true, target = that key chord).
   * @returns {Array<{cls: string, roman: string, kind?: string, tentative?: boolean, target?: string} | null>}
   *   cls ∈ tonic / sub / dom / secdom / pass; kind (pass only) ∈ borrowed /
   *   passing / chromatic; null for no-chord / unparseable cards.
   */
  function classify(chords, keyAt, opts) {
    const list = chords || [];
    const parsed = list.map((c) => (c && c.chord && c.chord !== "N" && c.chord !== "N.C." ? parseChord(c.chord) : null));
    // Next card on a different root: a held chord split over several cards,
    // or re-voiced on the same root (B7 → B), still resolves where the bass
    // of the harmony actually moves.
    const nextIdx = new Array(list.length).fill(-1);
    for (let i = list.length - 2; i >= 0; i--) {
      const j = i + 1;
      if (!parsed[j]) { nextIdx[i] = -1; continue; }
      const same = parsed[i] && parsed[j].root === parsed[i].root;
      nextIdx[i] = same ? nextIdx[j] : j;
    }
    const out = new Array(list.length).fill(null);
    const keys = list.map((_, i) => parseKey(keyAt ? keyAt(i) : "C"));

    function base(i) {
      const p = parsed[i], k = keys[i];
      const mode = k.minor ? "minor" : "major";
      const deg = (p.root - k.tonic + 12) % 12;
      return { p, mode, deg };
    }

    // Pass 1: diatonic chords.
    for (let i = 0; i < list.length; i++) {
      if (!parsed[i]) continue;
      const { p, mode, deg } = base(i);
      if (isDiatonic(deg, p.q, mode)) out[i] = { cls: FUNCTION[mode][deg], roman: roman(deg, p.q, mode) };
    }
    // Pass 2: secondary dominants, right to left so a chain (E7 A7 D7 G7 C)
    // sees its own next link already marked.
    for (let i = list.length - 1; i >= 0; i--) {
      if (!parsed[i] || out[i]) continue;
      const { p } = base(i);
      if (!DOMINANT_LIKE[p.q]) continue;
      const j = nextIdx[i];
      if (j < 0 || !out[j]) continue;
      const t = base(j);
      const fifth = (p.root + 5) % 12 === t.p.root;
      const tritoneSub = p.q === "dom" && (p.root + 11) % 12 === t.p.root;
      if (!fifth && !tritoneSub) continue;
      if (t.p.q === "dim" || t.p.q === "dim7") continue;     // no V/vii°
      const target = out[j].cls === "secdom" ? roman(t.deg, t.p.q, t.mode) : out[j].roman;
      const targetName = target.replace(/7$/, "");
      out[i] = { cls: "secdom", roman: (fifth ? "V" : "subV") + (p.q === "dom" ? "7" : "") + "/" + targetName };
    }
    // Open end (live): the sounding chord may still resolve a fifth down.
    const last = list.length - 1;
    if (opts && opts.openEnd && last >= 0 && parsed[last] && !out[last]) {
      const { p, mode, deg } = base(last);
      const tDeg = (deg + 5) % 12;
      const tQ = DIATONIC_PRIMARY[mode][tDeg];
      if (DOMINANT_LIKE[p.q] && tQ && tQ !== "dim") {
        const target = roman(tDeg, tQ, mode);
        out[last] = { cls: "secdom", tentative: true, target: (p.root + 5) % 12,
          roman: "V" + (p.q === "dom" ? "7" : "") + "/" + target };
      }
    }
    // Pass 3: everything else outside the key.
    for (let i = 0; i < list.length; i++) {
      if (!parsed[i] || out[i]) continue;
      const { p, mode, deg } = base(i);
      let kind = "chromatic";
      if (BORROWED[mode].some((b) => b[0] === deg && b[1] === p.q)) kind = "borrowed";
      else if (p.q === "dim" || p.q === "dim7" || p.q === "hdim") kind = "passing";
      out[i] = { cls: "pass", kind, roman: roman(deg, p.q, mode) };
    }
    return out;
  }

  const api = { classify, parseChord, parseKey, qualityOf };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.ChordFunction = api;
})(typeof window !== "undefined" ? window : this);
