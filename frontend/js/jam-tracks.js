/** LiveChord — Jam Tracks 風格曲集 */

(function () {
  const section = document.getElementById("secJamTracks");
  const styleSelect = document.getElementById("jamStyleSelect");
  const refreshListBtn = document.getElementById("jamRefreshList");
  const deleteStyleBtn = document.getElementById("jamDeleteStyle");
  const countEl = document.getElementById("jamStyleCount");
  const listEl = document.getElementById("jamTracksList");
  const playSeq = document.getElementById("jamPlaySeq");
  const playShuffle = document.getElementById("jamPlayShuffle");
  const playCircle = document.getElementById("jamPlayCircle");
  const addFolderBtn = document.getElementById("btnFolderAddJam");
  if (!section || !styleSelect || !listEl) return;

  const LS_KEY = "livechord_jam_style";
  // Month (YYYY-MM) the saved style was picked. In December the list opens on
  // Christmas unless the user picked something else during this December.
  const LS_MONTH_KEY = "livechord_jam_style_month";
  const SEASONAL_STYLE = "Christmas";
  const LIST_LIMIT = 100;
  let currentSeed = "";
  let currentMode = "shuffle";
  let currentTracks = [];
  let styleList = [];

  function _t(k, v) {
    return (window.LiveChordI18n && window.LiveChordI18n.t)
      ? window.LiveChordI18n.t(k, v)
      : k;
  }

  function _seed(style, mode) {
    return `${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 8)}_jam_${mode}_${style || ""}`;
  }

  function _queue(style, mode, seed) {
    return {
      source: "jam",
      mode,
      seed: seed || _seed(style, mode),
      style: style || "",
      label: style || "Jam",
    };
  }

  function _appendQueueParams(qs, queue) {
    qs.set("queue", queue.source);
    qs.set("queue_mode", queue.mode || "sequential");
    qs.set("queue_seed", queue.seed || "");
    if (queue.style) qs.set("queue_style", queue.style);
    if (queue.label) qs.set("queue_label", queue.label);
  }

  function goPlayer(path, queue) {
    const qs = new URLSearchParams({ path, autoplay: "1" });
    if (queue) _appendQueueParams(qs, queue);
    window.location.href = `/player?${qs.toString()}`;
  }

  async function playStyle(mode) {
    const style = styleSelect.value || "";
    if (mode === "circle") {
      // Circle of fifths: the server orders the whole style; start from its first song.
      try {
        const seed = _seed(style, "circle");
        const data = await API.playlist({ source: "jam", style, mode: "circle", seed, limit: 1 });
        const first = (data.tracks || [])[0];
        if (!first) { showToast(_t("toast.queue.empty"), 2500); return; }
        goPlayer(first.path, _queue(style, "circle", data.seed || seed));
      } catch (err) {
        showToast(_t("toast.queue.failed", { err: (err && err.message) || String(err) }), 3500);
      }
      return;
    }
    // Keep the queue seed aligned with the rendered list so play always
    // starts from a song the user can already see on screen.
    if (mode === "shuffle" || !currentTracks.length) {
      await loadStyleTracks(style, { fresh: mode === "shuffle" });
    }
    if (!currentTracks.length) {
      showToast(_t("toast.queue.empty"), 2500);
      return;
    }

    const queue = _queue(style, currentMode || "shuffle", currentSeed);
    goPlayer(currentTracks[0].path, queue);
  }

  function renderTracks(tracks) {
    if (!tracks.length) {
      listEl.innerHTML = `<div class="empty" style="padding:20px;color:var(--text-dim)">${escapeHtml(_t("home.jam.empty"))}</div>`;
      return;
    }
    let html = "";
    for (const t of tracks) {
      const coverUrl = API.trackCoverUrl(t.path);
      const title = t.title || t.path.split("/").pop().replace(/\.flac$/i, "");
      const artist = t.artist || "";
      html += `
        <div class="grid-item jam-track-item" data-path="${escapeHtml(t.path)}" title="${escapeHtml(t.style || "")}${t.score != null ? ` · score ${t.score}` : ""}">
          <button type="button" class="jam-remove-btn" data-path="${escapeHtml(t.path)}"
                  title="${escapeHtml(_t("home.jam.remove_title"))}" aria-label="${escapeHtml(_t("home.jam.remove_title"))}">×</button>
          <img class="cover" src="${coverUrl}" loading="lazy" onerror="this.style.display='none';this.nextElementSibling.style.display='flex'" alt="">
          <div class="cover-placeholder" style="display:none">&#x1F3B5;</div>
          <div class="info">
            <div class="title">${escapeHtml(title)}</div>
            ${artist ? `<div class="subtitle" style="font-size:0.75em;opacity:0.6">${escapeHtml(artist)}</div>` : ""}
          </div>
        </div>`;
    }
    listEl.innerHTML = html;
    listEl.querySelectorAll(".jam-remove-btn").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.preventDefault();
        e.stopPropagation();
        removeTrack(btn.dataset.path, btn.closest(".jam-track-item"));
      });
    });
    listEl.querySelectorAll(".jam-track-item").forEach((el) => {
      el.addEventListener("click", () => {
        const style = styleSelect.value || "";
        goPlayer(el.dataset.path, _queue(style, currentMode || "shuffle", currentSeed));
      });
    });
  }

  async function loadStyleTracks(style, opts = {}) {
    const fresh = Boolean(opts.fresh);
    if (fresh || !currentSeed) currentSeed = _seed(style, "shuffle");
    currentMode = "shuffle";
    listEl.innerHTML = `<div class="empty" style="padding:20px;color:var(--text-dim)">${escapeHtml(_t("common.loading"))}</div>`;
    try {
      const data = await API.playlist({
        source: "jam",
        style,
        mode: "shuffle",
        seed: currentSeed,
        limit: LIST_LIMIT,
      });
      currentSeed = data.seed || currentSeed;
      currentTracks = data.tracks || [];
      countEl.textContent = _t("home.jam.count", { n: data.total });
      renderTracks(currentTracks);
    } catch (err) {
      currentTracks = [];
      listEl.innerHTML = `<div class="empty" style="padding:20px;color:var(--text-dim)">${escapeHtml(_t("home.jam.failed", { err: err.message }))}</div>`;
    }
  }

  // POST that surfaces the backend's HTTPException detail (API.post only
  // reports the status line).
  async function _post(url, body) {
    const res = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || `${res.status} ${res.statusText}`);
    return data;
  }

  function renderStyles(keep) {
    styleSelect.innerHTML = styleList
      .map((s) => `<option value="${escapeHtml(s.name)}">${escapeHtml(s.name)} (${s.count})</option>`)
      .join("");
    if (keep && styleList.some((s) => s.name === keep)) styleSelect.value = keep;
  }

  async function reloadStyles() {
    const data = await API.jamTracksStyles();
    styleList = data.styles || [];
    renderStyles(styleSelect.value);
  }

  // × on a song card: hide it from this style (the audio file stays).
  async function removeTrack(path, el) {
    const style = styleSelect.value || "";
    const t = currentTracks.find((x) => x.path === path);
    const name = (t && t.title) || path.split("/").pop();
    if (!style || !confirm(_t("home.jam.remove_confirm", { title: name, style }))) return;
    try {
      const res = await _post("/api/jam_tracks/remove", { style, path });
      currentTracks = currentTracks.filter((x) => x.path !== path);
      if (el) el.remove();
      if (!currentTracks.length) renderTracks([]);
      countEl.textContent = _t("home.jam.count", { n: res.count });
      await reloadStyles();
      showToast(_t("toast.jam.removed", { title: name }), 2000);
    } catch (err) {
      showToast(_t("toast.jam.failed", { err: err.message }), 3500);
    }
  }

  // 🗑 next to the style picker: delete the whole style (audio stays).
  async function deleteStyle() {
    const style = styleSelect.value || "";
    const s = styleList.find((x) => x.name === style);
    if (!style || !confirm(_t("home.jam.delete_style_confirm", { style, n: s ? s.count : 0 }))) return;
    try {
      await _post("/api/jam_tracks/delete_style", { style });
      await reloadStyles();
      if (!styleList.length) { section.style.display = "none"; return; }
      const next = styleList[0].name;
      styleSelect.value = next;
      localStorage.setItem(LS_KEY, next);
      await loadStyleTracks(next, { fresh: true });
      showToast(_t("toast.jam.style_deleted", { style }), 2500);
    } catch (err) {
      showToast(_t("toast.jam.failed", { err: err.message }), 3500);
    }
  }

  // ＋ Jam next to the library folder ▶/🔀: pick a style (or a new one).
  let menuEl = null;
  function closeAddMenu() {
    if (menuEl) { menuEl.remove(); menuEl = null; }
    document.removeEventListener("click", _outsideClose, true);
  }
  function _outsideClose(e) {
    if (menuEl && !menuEl.contains(e.target) && e.target !== addFolderBtn) closeAddMenu();
  }
  function openAddMenu() {
    if (menuEl) { closeAddMenu(); return; }
    const folder = (addFolderBtn && addFolderBtn.dataset.path) || "";
    menuEl = document.createElement("div");
    menuEl.className = "jam-add-menu";
    menuEl.setAttribute("role", "menu");
    menuEl.innerHTML =
      `<div class="jam-add-head">${escapeHtml(_t("home.jam.add_head", { folder: folder || _t("home.queue.all_music") }))}</div>` +
      styleList.map((s) => `<button type="button" role="menuitem" data-style="${escapeHtml(s.name)}">${escapeHtml(s.name)} <small>(${s.count})</small></button>`).join("") +
      `<button type="button" role="menuitem" class="jam-add-new" data-new="1">${escapeHtml(_t("home.jam.add_new"))}</button>`;
    document.body.appendChild(menuEl);
    const r = addFolderBtn.getBoundingClientRect();
    const w = menuEl.offsetWidth;
    menuEl.style.left = `${Math.max(8, Math.min(window.innerWidth - w - 8, r.right - w))}px`;
    menuEl.style.top = `${r.bottom + window.scrollY + 6}px`;
    menuEl.addEventListener("click", async (e) => {
      const b = e.target.closest("button");
      if (!b) return;
      let style = b.dataset.style;
      if (b.dataset.new) {
        style = (prompt(_t("home.jam.add_new_prompt")) || "").trim();
        if (!style) return;
      }
      closeAddMenu();
      await addFolder(folder, style);
    });
    setTimeout(() => document.addEventListener("click", _outsideClose, true), 0);
  }

  async function addFolder(folder, style) {
    showToast(_t("toast.jam.adding"), 1500);
    try {
      const res = await _post("/api/jam_tracks/add_folder", { folder, style });
      await reloadStyles();
      if (styleSelect.value === style) await loadStyleTracks(style, { fresh: true });
      showToast(_t("toast.jam.added", { n: res.added + res.restored, style, already: res.already }), 3000);
    } catch (err) {
      showToast(_t("toast.jam.failed", { err: err.message }), 3500);
    }
  }

  async function init() {
    try {
      const cfg = await fetch("/api/config/public").then((r) => r.json()).catch(() => ({}));
      if (cfg.deployment_mode && cfg.deployment_mode !== "personal") return;

      const data = await API.jamTracksStyles();
      const styles = data.styles || [];
      if (!styles.length) return;

      section.style.display = "";
      styleList = styles;
      renderStyles();
      if (addFolderBtn) {
        addFolderBtn.style.display = "";
        addFolderBtn.addEventListener("click", (e) => { e.preventDefault(); openAddMenu(); });
      }

      const now = new Date();
      const thisMonth = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}`;
      const saved = localStorage.getItem(LS_KEY);
      const savedThisMonth = localStorage.getItem(LS_MONTH_KEY) === thisMonth;
      const has = (name) => name && styles.some((s) => s.name === name);
      let initial = has(saved) ? saved : styles[0].name;
      if (now.getMonth() === 11 && has(SEASONAL_STYLE) && !savedThisMonth) {
        initial = SEASONAL_STYLE;
      }
      styleSelect.value = initial;
      if (playSeq) playSeq.addEventListener("click", (e) => {
        e.preventDefault();
        playStyle("sequential");
      });
      if (playShuffle) playShuffle.addEventListener("click", (e) => {
        e.preventDefault();
        playStyle("shuffle");
      });
      if (playCircle) playCircle.addEventListener("click", (e) => {
        e.preventDefault();
        playStyle("circle");
      });

      styleSelect.addEventListener("change", () => {
        localStorage.setItem(LS_KEY, styleSelect.value);
        localStorage.setItem(LS_MONTH_KEY, `${new Date().getFullYear()}-${String(new Date().getMonth() + 1).padStart(2, "0")}`);
        loadStyleTracks(styleSelect.value, { fresh: true });
      });

      if (deleteStyleBtn) {
        deleteStyleBtn.addEventListener("click", (e) => { e.preventDefault(); deleteStyle(); });
      }

      if (refreshListBtn) {
        refreshListBtn.addEventListener("click", (e) => {
          e.preventDefault();
          loadStyleTracks(styleSelect.value || "", { fresh: true });
        });
      }

      await loadStyleTracks(initial, { fresh: true });
    } catch (err) {
      console.warn("Jam Tracks init failed:", err);
      section.style.display = "none";
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
