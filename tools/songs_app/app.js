/* Songs app. The server owns the data; ST is its latest state. */
(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const h = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };
  const btn = (text, cls, fn) => { const b = h("button", "btn" + (cls ? " " + cls : ""), text); b.type = "button"; b.onclick = fn; return b; };
  const plural = (n, w) => `${n} ${w}${n === 1 ? "" : "s"}`;
  const SRC = { album: "from your album list", artist: "from this artist's album", spotify: "from Spotify", me: "yours" };
  let ST = null, busy = false, editing = null;
  const syncing = new Set();
  const reviews = new Map();  // playlist key -> what the dropped file would change

  async function api(path, body, headers = {}) {
    const raw = body instanceof Blob || typeof body === "string";
    const res = await fetch(path, body === undefined ? {} : { method: "POST", body: raw ? body : JSON.stringify(body), headers });
    const j = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(j.error || `Request failed (${res.status})`);
    return j;
  }
  const fail = (e) => { $("err").hidden = !e; $("err").textContent = e ? e.message || e : ""; if (e) $("err").scrollIntoView({ block: "center" }); };
  const act = (fn) => async (...a) => { fail(null); try { await fn(...a); } catch (e) { fail(e); } };
  const status = (t) => { $("status").textContent = t; };

  function dropZone(el, input, onFiles) {
    input.addEventListener("change", () => { if (input.files.length) onFiles([...input.files]); input.value = ""; });
    el.addEventListener("dragover", (e) => { e.preventDefault(); el.classList.add("over"); });
    el.addEventListener("dragleave", () => el.classList.remove("over"));
    el.addEventListener("drop", (e) => { e.preventDefault(); el.classList.remove("over"); if (e.dataTransfer.files.length) onFiles([...e.dataTransfer.files]); });
  }
  addEventListener("dragover", (e) => e.preventDefault());  // a missed drop shouldn't navigate away
  addEventListener("drop", (e) => e.preventDefault());

  // ---------- playlists ----------
  function listCard(l) {
    const box = h("div", "panel");
    const head = h("div", "p-head");
    head.append(h("h3", null, l.name), h("span", "tag", l.public ? "Public" : "Only on this computer"));
    const meta = h("p", "p-meta", l.updated ? `${plural(l.ids.length, "track")} · last saved ${l.updated} · ` : "Not synced yet · ");
    const a = h("a", null, "Open in Spotify"); a.href = `https://open.spotify.com/playlist/${l.spotify_id}`; a.target = "_blank"; a.rel = "noopener";
    meta.append(a);
    box.append(head, meta);
    if (reviews.has(l.key)) box.append(reviewBox(l, reviews.get(l.key)));
    else {
      if (ST.hasKey) {
        const b = btn(syncing.has(l.key) ? "Syncing…" : "Sync from Spotify", "", act(() => syncList(l)));
        b.disabled = syncing.has(l.key); box.append(b);
      }
      box.append(byFile(l));
    }
    const set = h("div", "settings");
    const num = (label, field, title) => {
      const w = h("label", null, label), i = h("input"); i.type = "number"; i.min = 0; i.value = l[field] || ""; i.title = title; i.placeholder = "0";
      i.onchange = act(async () => apply(await api("/api/list", { key: l.key, changes: { [field]: i.value || 0 } })));
      w.append(i); return w;
    };
    set.append(num("Ranked through #", "ranked_through", "Tracks below this show without a rank"), num("Cutoff after #", "cutoff", "Where the line goes. 0 for no line"));
    const pub = h("label"), c = h("input"); c.type = "checkbox"; c.checked = l.public;
    c.onchange = act(async () => {
      const ask = c.checked ? `Make “${l.name}” public? Its tracks and order will go to GitHub the next time you publish.`
        : `Take “${l.name}” off the site? It comes down the next time you publish, but anything already published stays in GitHub's history.`;
      if (!confirm(ask)) { c.checked = l.public; return; }
      apply(await api("/api/list", { key: l.key, changes: { public: c.checked } }));
    });
    pub.append(c, document.createTextNode("Public")); set.append(pub);
    box.append(set);
    return box;
  }
  async function syncList(l) {
    syncing.add(l.key); renderLists();
    try { reviews.set(l.key, await api(`/api/sync?list=${encodeURIComponent(l.key)}`, "")); }
    catch (e) { throw new Error(`${l.name}: ${e.message}`); }
    finally { syncing.delete(l.key); renderLists(); }
  }
  // the fallback: an Exportify file, or pasted links when only the order changed
  function byFile(l) {
    const box = h("details", "by-file"); box.open = !ST.hasKey;
    const p = h("p", "hint", "Export the playlist to CSV at "), a = h("a", null, "exportify.app"); a.href = "https://exportify.app/"; a.target = "_blank"; a.rel = "noopener"; p.append(a, document.createTextNode("."));
    const d = h("label", "drop small"), inp = h("input"); inp.type = "file"; inp.accept = ".csv,text/csv"; inp.hidden = true;
    d.append(inp, h("span", null, `Drop the Exportify file for “${l.name}” here, or click to choose`));
    dropZone(d, inp, act(async ([f]) => { reviews.set(l.key, await api(`/api/import?list=${encodeURIComponent(l.key)}`, f)); renderLists(); }));
    box.append(h("summary", null, "Use a file instead"), p, d);
    if (l.ids.length) {
      const t = h("input"); t.placeholder = "Only the order changed? Paste track links copied from Spotify"; t.style.width = "100%"; t.setAttribute("aria-label", `Paste track links for ${l.name}`);
      t.addEventListener("paste", act(async (e) => {
        e.preventDefault();
        reviews.set(l.key, await api(`/api/links?list=${encodeURIComponent(l.key)}`, e.clipboardData.getData("text/plain"))); renderLists();
      }));
      box.append(t);
    }
    return box;
  }
  function reviewBox(l, r) {
    const b = h("div", "review");
    b.append(h("p", null, r.first ? `${plural(r.count, "track")}, starting with ${r.top.join(", ")}.`
      : `${plural(r.count, "track")}. Since ${r.since}: ${r.added.length} added, ${r.cut.length} cut.`));
    r.warnings.forEach((w) => b.append(h("p", "warn-line", w)));
    [["Added", r.added], ["Cut", r.cut]].forEach(([t, xs]) => {
      if (!xs.length) return;
      const d = h("details"), ul = h("ul"); d.append(h("summary", null, `${t} (${xs.length})`), ul); xs.forEach((x) => ul.append(h("li", null, x))); b.append(d);
    });
    const acts = h("div", "acts");
    acts.append(btn("Save", "primary", act(async () => { const s = await api("/api/commit", { list: l.key }); reviews.delete(l.key); apply(s); status("Saved"); findCovers(s.todo); })),
      btn("Cancel", "", act(async () => { await api("/api/cancel", { list: l.key }); reviews.delete(l.key); renderLists(); })));
    b.append(acts);
    return b;
  }
  let editKey = false;
  function renderLists() {
    $("sync-bar").hidden = !ST.hasKey; $("key-form").hidden = ST.hasKey && !editKey;
    $("sync-all").disabled = syncing.size > 0;
    $("lists").replaceChildren(...ST.lists.map(listCard));
  }
  $("sync-all").onclick = act(async () => { for (const l of ST.lists) await syncList(l); });
  $("key-change").onclick = () => { editKey = !editKey; renderLists(); };
  $("key-form").addEventListener("submit", (e) => { e.preventDefault(); act(async () => {
    const s = await api("/api/spotify-key", { id: $("key-id").value, secret: $("key-secret").value });
    $("key-form").reset(); editKey = false; apply(s); status("Spotify connected");
  })(); });
  $("add").addEventListener("submit", (e) => { e.preventDefault(); act(async () => {
    apply(await api("/api/add-list", { name: $("add-name").value, link: $("add-link").value })); $("add").reset();
  })(); });

  // ---------- my plays ----------
  function renderPlays() {
    $("plays-state").textContent = ST.playsAsof ? `Counted through ${ST.playsAsof}. New tracks are counted from the same history when you add them.` : "No listening history yet.";
  }
  dropZone($("hist-drop"), $("hist-file"), act(async (files) => {
    $("plays-state").textContent = "Counting…";
    try {
      for (const f of files) await api("/api/history", f, { "X-Filename": encodeURIComponent(f.name) });
    } catch (e) { await api("/api/history-done", {}).catch(() => {}); await refresh(); throw e; }
    const r = await api("/api/history-done", {});
    await refresh();
    $("plays-state").textContent = `Counted ${r.streams.toLocaleString()} plays through ${r.asof}. Found plays for ${r.matched} of ${r.tracks} tracks.`;
  }));

  // covers an import didn't include, looked up quietly after saving
  async function findCovers(ids) {
    if (busy || !ids.length) return;
    busy = true;
    let off = 0;
    for (let i = 0; i < ids.length && off < 3; i++) {
      status(`Looking for missing covers, ${i + 1} of ${ids.length}…`);
      const r = await api("/api/lookup", { id: ids[i] }).catch(() => ({ offline: true }));
      off = r.offline ? off + 1 : 0;
    }
    busy = false;
    await refresh();
    const left = ST.todo.length;
    status(off >= 3 ? "Saved. Couldn't reach the sites that have covers." : left ? `Saved. ${plural(left, "cover")} still missing.` : "Saved");
  }

  // ---------- tracks ----------
  function renderTracks() {
    const l = ST.lists.find((x) => x.key === $("which").value) || ST.lists[0];
    if (!l) return;
    const q = $("q").value.trim().toLowerCase(), need = $("need").value;
    const rows = l.ids.map((id, i) => [i + 1, ST.tracks[id]]).filter(([, t]) =>
      (!q || `${t.title} ${t.artist} ${t.album} ${t.genre}`.toLowerCase().includes(q)) &&
      (!need || (need === "genre" ? !t.genre : need === "art" ? !t.art_url : t.genre_src !== "me" && t.genre_src !== "album")));
    $("count").textContent = l.ids.length ? `${rows.length} of ${l.ids.length}` : "";
    $("tracks").replaceChildren(...rows.map(([pos, t]) => trackRow(pos, t)));
    if (!rows.length) $("tracks").append(h("p", "hint", l.ids.length ? "Nothing matches." : "Sync this playlist to see its tracks."));
  }
  function trackRow(pos, t) {
    const r = h("div", "trk");
    const art = t.art_url ? Object.assign(new Image(), { src: t.art_url, alt: "", loading: "lazy", referrerPolicy: "no-referrer" }) : h("span", "noart");
    const nm = h("div", "nm"); nm.append(h("b", null, t.title), h("span", null, t.artist));
    const g = h("div", "g-cell"), i = h("input"), s = h("small", null, t.genre ? SRC[t.genre_src] || "" : "needs a genre");
    i.value = t.genre; i.setAttribute("list", "genres"); i.setAttribute("aria-label", `Genre for ${t.title}`);
    i.onchange = act(async () => { const n = await api("/api/track", { id: t.track_id, changes: { genre: i.value } }); ST.tracks[t.track_id] = Object.assign(t, n); s.textContent = t.genre ? SRC[t.genre_src] || "" : "needs a genre"; status("Saved"); });
    i.onkeydown = (e) => { if (e.key === "Enter") { const all = [...document.querySelectorAll(".g-cell input")]; (all[all.indexOf(i) + 1] || i).focus(); if (all[all.length - 1] === i) i.blur(); } };
    g.append(i, s);
    r.append(h("span", "pos", String(pos)), art, nm, h("div", "alb", t.album), g, btn("Edit", "", () => openEdit(t)));
    return r;
  }
  function openEdit(t) {
    editing = t; $("edit-err").hidden = true;
    for (const el of $("edit-form").elements) if (el.name) el.value = t[el.name] || "";
    $("edit").showModal();
  }
  $("edit-cancel").onclick = () => $("edit").close();
  $("edit-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const n = await api("/api/track", { id: editing.track_id, changes: Object.fromEntries(new FormData($("edit-form"))) });
      ST.tracks[editing.track_id] = n; $("edit").close(); renderTracks(); status("Saved");
    } catch (x) { $("edit-err").hidden = false; $("edit-err").textContent = x.message; }
  });
  ["which", "need"].forEach((i) => $(i).addEventListener("change", renderTracks));
  $("q").addEventListener("input", renderTracks);

  // ---------- preview and publish ----------
  $("preview").onclick = act(async () => {
    const w = open("", "_blank");
    try { await api("/api/preview", {}); } catch (e) { w?.close(); throw e; }
    const u = `/site/songs.html?year=${ST.year}`;
    if (w) w.location = u; else location = u;
  });
  $("publish").onclick = act(async () => {
    const pub = ST.lists.filter((l) => l.public && l.ids.length);
    if (!pub.length) throw new Error("Sync a public playlist first.");
    if (!confirm(`Publish ${pub.map((l) => `“${l.name}” (${plural(l.ids.length, "track")})`).join(" and ")} to your public site?`)) return;
    $("publish").disabled = true; status("Publishing…");
    try {
      const r = await api("/api/publish", {});
      $("log").hidden = false; $("log").textContent = r.log;
      status(r.ok ? "Published. The site updates in a couple of minutes." : "Couldn't publish. The details are below.");
    } finally { $("publish").disabled = false; }
  });

  // ---------- state ----------
  function apply(s) {
    ST = s;
    $("year-label").textContent = `· ${s.year}`;
    $("sync").hidden = !s.sync; $("sync").textContent = s.sync;
    const keep = $("which").value;
    $("which").replaceChildren(...s.lists.map((l) => { const o = h("option", null, l.name); o.value = l.key; return o; }));
    if (s.lists.some((l) => l.key === keep)) $("which").value = keep;
    $("genres").replaceChildren(...s.genres.map((g) => { const o = h("option"); o.value = g; return o; }));
    renderLists(); renderPlays(); renderTracks();
  }
  const refresh = async () => apply(await api("/api/state"));
  act(refresh)();
})();
