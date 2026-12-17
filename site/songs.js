/* Songs page. Reads data/songs-<year>.json written by tools/build.py (see tools/songcore.py). */
(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const h = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };
  const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const fmtDate = (d) => { const [, m, day] = d.split("-"); return `${MONTHS[+m - 1]} ${+day}`; };
  const fmtLong = (d) => { const [y, m, day] = d.split("-"); return day ? `${MONTHS[+m - 1]} ${+day}, ${y}` : m ? `${MONTHS[+m - 1]} ${y}` : y; };
  const fmtLen = (ms) => { const s = Math.round(ms / 1000); return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`; };
  const fmtNum = (n) => n.toLocaleString("en-US");
  const plural = (n, w) => `${n} ${w}${n === 1 ? "" : "s"}`;
  const MOVE_MIN = 5;  // same rule as the albums page
  const qs = new URLSearchParams(location.search);
  const store = { get(k) { try { return localStorage.getItem(k); } catch (e) { return null; } }, set(k, v) { try { localStorage.setItem(k, v); } catch (e) { /* storage blocked */ } } };
  const narrowMq = matchMedia("(max-width: 760px)");
  const S = { data: null, list: null, si: 0, sort: "rank", desc: false, q: "", on: {} };

  // ---------- theme (shared with the albums page) ----------
  const root = document.documentElement;
  if (store.get("theme")) root.dataset.theme = store.get("theme");
  $("theme").addEventListener("click", () => {
    const dark = root.dataset.theme ? root.dataset.theme === "dark" : matchMedia("(prefers-color-scheme: dark)").matches;
    root.dataset.theme = dark ? "light" : "dark"; store.set("theme", root.dataset.theme);
  });

  // ---------- the list as of one update ----------
  const snap = () => S.list.snaps[S.si];
  const rankAt = (sn, id) => { const i = sn.ids.indexOf(id); return i >= 0 && i < sn.ranked ? i + 1 : null; };
  let rows = [];
  function computeRows() {
    const sn = snap(), prev = S.si > 0 ? S.list.snaps[S.si - 1] : null;
    const moves = new Map();
    if (prev) {  // places gained among tracks ranked both times
      const now = sn.ids.slice(0, sn.ranked), before = prev.ids.slice(0, prev.ranked);
      const a = before.filter((i) => now.includes(i)), b = now.filter((i) => before.includes(i));
      b.forEach((id, k) => moves.set(id, a.indexOf(id) - k));
    }
    rows = sn.ids.map((id, i) => {
      const on = S.data.lists.filter((l) => l !== S.list && l.snaps[l.snaps.length - 1].ids.includes(id)).map((l) => l.name);
      return {
        ...S.data.tracks[id], id, pos: i + 1, rank: i < sn.ranked ? i + 1 : null, bubble: S.list.cutoff > 0 && i >= S.list.cutoff,
        isNew: !!prev && !S.list.snaps.slice(0, S.si).some((s) => s.ids.includes(id)), move: moves.get(id) ?? null,
        hist: S.list.snaps.slice(0, S.si + 1).map((s) => ({ d: s.date, r: rankAt(s, id) })), on,
      };
    });
  }

  // ---------- columns ----------
  const text = (k, cls) => (t) => h("span", cls, t[k] || "");
  const number = (k) => (t) => document.createTextNode(t[k] == null ? "" : fmtNum(t[k]));
  const multi = () => S.list.snaps.length > 1;
  const COLS = [
    { k: "rank", label: "#", menu: "Custom order", fixed: true, cls: "num c-rank", val: (t) => t.pos, cell: rankCell },
    { k: "art", label: "Cover", head: "", nosort: true, wide: 1, narrow: 1, cls: "c-art", has: () => true, cell: artCell },
    { k: "title", label: "Track", fixed: true, cls: "c-track", val: (t) => t.title, cell: titleCell },
    { k: "artist", label: "Artist", wide: 1, narrow: 1, cls: "c-artist", val: (t) => t.artist, cell: text("artist") },
    { k: "album", label: "Album", wide: 1, cls: "c-album dim2", val: (t) => t.album, cell: text("album") },
    { k: "genre", label: "Genre", wide: 1, narrow: 1, cls: "dim2", val: (t) => t.genre, cell: text("genre") },
    { k: "released", label: "Released", wide: 1, desc: 1, cls: "nowrap dim2", val: (t) => t.released, cell: (t) => document.createTextNode(t.released ? fmtLong(t.released) : "") },
    { k: "length", label: "Length", wide: 1, cls: "num dim2", val: (t) => t.length, cell: (t) => document.createTextNode(t.length ? fmtLen(t.length) : "") },
    { k: "my", label: "My plays", wide: 1, desc: 1, cls: "num", val: (t) => t.my, cell: number("my") },
    { k: "fmP", label: "Last.fm plays", wide: 1, desc: 1, cls: "num dim2", val: (t) => t.fmP, cell: number("fmP") },
    { k: "fmL", label: "Last.fm listeners", desc: 1, cls: "num dim2", val: (t) => t.fmL, cell: number("fmL") },
    { k: "pop", label: "Spotify popularity", desc: 1, cls: "num dim2", val: (t) => t.pop, cell: number("pop") },
    { k: "label", label: "Label", cls: "dim2", val: (t) => t.label, cell: text("label") },
    { k: "added", label: "Added", desc: 1, cls: "nowrap dim2", val: (t) => t.added, cell: (t) => document.createTextNode(t.added ? fmtLong(t.added) : "") },
    { k: "on", label: "Also on", cls: "dim2", val: (t) => t.on.join(", "), has: () => S.data.lists.length > 1, cell: (t) => document.createTextNode(t.on.join(", ")) },
    { k: "move", label: "Move", wide: 1, desc: 1, cls: "nowrap", val: (t) => t.move, has: multi, cell: moveCell },
    { k: "hist", label: "Rank history", nosort: true, wide: 1, cls: "", has: multi, cell: spark },
  ];
  const col = (k) => COLS.find((c) => c.k === k);
  const hasData = (c) => c.fixed || (c.has ? c.has() : rows.some((t) => c.val(t) != null && c.val(t) !== ""));
  const layout = () => (narrowMq.matches ? "narrow" : "wide");
  const isOn = (c) => c.fixed || (hasData(c) && (S.on[c.k] ?? !!c[layout()]));
  const loadCols = () => { try { S.on = JSON.parse(store.get("songs-cols-" + layout())) || {}; } catch (e) { S.on = {}; } };
  const url = (t) => (t.id.startsWith("local-") ? null : `https://open.spotify.com/track/${t.id}`);
  const link = (t, cls) => { const u = url(t), a = h(u ? "a" : "span", cls); if (u) { a.href = u; a.target = "_blank"; a.rel = "noopener"; } return a; };

  function rankCell(t) {
    if (t.rank) return document.createTextNode(String(t.rank));
    const s = h("span", "none", "–"); s.title = "Not ranked yet"; s.setAttribute("aria-label", "Not ranked yet"); return s;
  }
  function artCell(t) {
    const a = link(t), c = h("div", "cover tiny");
    if (url(t)) a.setAttribute("aria-label", `${t.title} on Spotify`);
    const blank = () => { const g = h("div", "cover-gen"); let k = 0; for (const ch of t.id) k = (k * 31 + ch.charCodeAt(0)) >>> 0;
      g.style.background = `linear-gradient(${k % 180}deg, oklch(.5 .09 ${k % 360}), oklch(.28 .07 ${(k + 50) % 360}))`; g.append(h("div", "cg-t", (t.album || t.title)[0].toUpperCase())); g.setAttribute("aria-hidden", "true"); return g; };
    if (t.art) {
      const i = new Image(); i.alt = ""; i.loading = "lazy"; i.decoding = "async"; i.referrerPolicy = "no-referrer"; i.onerror = () => i.replaceWith(blank()); i.src = t.art; c.append(i);
    } else c.append(blank());
    a.append(c); return a;
  }
  function titleCell(t) {
    const f = document.createDocumentFragment(), a = link(t, url(t) ? "" : "t"); a.textContent = t.title; f.append(a);
    if (t.explicit) { const x = h("span", "x", "E"); x.title = "Explicit"; f.append(x); }
    if (t.bubble && S.sort !== "rank") f.append(h("span", "bub", "on the bubble"));
    if (narrowMq.matches && isOn(col("artist"))) f.append(h("span", "by", t.artist));
    return f;
  }
  function badge(t) {
    if (t.isNew) return h("span", "badge new", "New");
    if (t.move == null || Math.abs(t.move) <= MOVE_MIN) return null;
    const b = h("span", "badge " + (t.move > 0 ? "up" : "down"), (t.move > 0 ? "▲" : "▼") + Math.abs(t.move));
    b.setAttribute("aria-label", `${t.move > 0 ? "up" : "down"} ${Math.abs(t.move)} places`); return b;
  }
  function moveCell(t) { return badge(t) || document.createTextNode(""); }
  function spark(t) {
    const W = 96, H = 26, ns = "http://www.w3.org/2000/svg", svg = document.createElementNS(ns, "svg");
    const pts = t.hist.map((p, i) => ({ ...p, i })), got = pts.filter((p) => p.r);
    if (!got.length) return document.createTextNode("");
    const label = got.map((p) => `${fmtDate(p.d)} #${p.r}`).join(" → ");
    svg.setAttribute("class", "spark"); svg.setAttribute("width", W); svg.setAttribute("height", H); svg.setAttribute("role", "img"); svg.setAttribute("aria-label", label);
    const add = (n, at) => { const e = document.createElementNS(ns, n); for (const k in at) e.setAttribute(k, at[k]); svg.append(e); return e; };
    const worst = Math.max(10, ...got.map((p) => p.r)), x = (i) => (pts.length > 1 ? 5 + (i / (pts.length - 1)) * (W - 10) : W / 2), y = (r) => 4 + ((r - 1) / (worst - 1)) * (H - 8);
    let d = ""; pts.forEach((p, i) => { if (p.r) d += `${pts[i - 1]?.r ? "L" : "M"}${x(i).toFixed(1)},${y(p.r).toFixed(1)}`; });
    add("path", { class: "sl", d }); add("title", {}).textContent = label;
    const last = got[got.length - 1]; add("circle", { class: "sd", cx: x(last.i), cy: y(last.r), r: 3.5 });
    return svg;
  }

  // ---------- table ----------
  function setSort(k, desc) { S.sort = k; S.desc = desc ?? !!col(k).desc; remember(); renderTable(); }
  function sorted() {
    const q = S.q.trim().toLowerCase();
    const out = rows.filter((t) => !q || [t.title, t.artist, t.album, t.genre].join(" ").toLowerCase().includes(q));
    const c = col(S.sort), sign = S.desc ? -1 : 1, blank = (v) => v == null || v === "";
    return out.sort((a, b) => {
      const x = c.val(a), y = c.val(b);
      if (blank(x) || blank(y)) return blank(x) - blank(y) || a.pos - b.pos;  // blanks last either way
      return (typeof x === "number" ? x - y : x.localeCompare(y, "en", { sensitivity: "base", numeric: true })) * sign || a.pos - b.pos;
    });
  }
  function separator(cls, title, note, span) {
    const tr = h("tr", "sep" + cls), td = h("td"), box = h("div"); td.colSpan = span; box.append(h("b", null, title)); if (note) box.append(h("span", null, note)); td.append(box); tr.append(td); return tr;
  }
  function renderTable() {
    if (!hasData(col(S.sort))) { S.sort = "rank"; S.desc = false; }
    const cols = COLS.filter((c) => isOn(c) && !(c.k === "artist" && narrowMq.matches)), list = sorted(), sn = snap(), custom = S.sort === "rank";
    const hr = h("tr");
    cols.forEach((c) => {
      const th = h("th", c.cls.includes("num") ? "num" : ""); th.scope = "col";
      if (c.nosort) th.textContent = c.head ?? c.label;
      else {
        const b = h("button", null, c.label + (S.sort === c.k && c.k !== "rank" ? (S.desc ? " ↓" : " ↑") : "")); b.type = "button";
        b.title = c.k === "rank" ? "Custom order" : `Sort by ${c.label.toLowerCase()}`;
        b.onclick = () => (S.sort === c.k ? setSort(c.k, !S.desc) : setSort(c.k));
        if (S.sort === c.k) th.setAttribute("aria-sort", S.desc ? "descending" : "ascending");
        th.append(b);
      }
      hr.append(th);
    });
    $("head").replaceChildren(hr);

    const body = [], cut = S.list.cutoff, total = sn.ids.length;
    let ten = null, side = null;  // separators follow list positions, so they survive a search
    const region = (t) => [t.rank ? Math.floor((t.rank - 1) / 10) : "rest", t.bubble];
    list.forEach((t) => {
      if (custom && sn.ranked) {
        const [g, b] = region(t);
        if (cut && side !== null && b !== side || cut && side === null && b && !S.desc) {
          const over = total - cut;
          body.push(b ? separator(" cut", `Top ${cut} cutoff`, `${plural(over, "track")} on the bubble${S.desc ? " above" : " below"}`, cols.length) : separator(" cut", `Top ${cut}`, "", cols.length));
        }
        if (g !== ten) {
          if (g === "rest") body.push(separator(" soft", "Not ranked yet", "In the running, but in no particular order", cols.length));
          else { const a = g * 10 + 1, z = Math.min(a + 9, sn.ranked); body.push(separator("", a === z ? String(a) : `${a}–${z}`, "", cols.length)); }
        }
        ten = g; side = b;
      } else if (custom && cut) {
        if (t.bubble && !side) body.push(separator(" cut", `Top ${cut} cutoff`, `${plural(total - cut, "track")} on the bubble`, cols.length));
        side = t.bubble;
      }
      const tr = h("tr", "s");
      cols.forEach((c) => { const td = h("td", c.cls); td.append(c.cell(t)); tr.append(td); });
      body.push(tr);
    });
    if (!list.length) { const tr = h("tr"), td = h("td", "empty", "Nothing matches that search."); td.colSpan = cols.length; tr.append(td); body.push(tr); }
    $("body").replaceChildren(...body);
    $("count").textContent = list.length === total ? plural(total, "track") : `${list.length} of ${plural(total, "track")}`;

    $("sort").replaceChildren(...COLS.filter((c) => !c.nosort && hasData(c)).map((c) => { const o = h("option", null, c.menu || c.label); o.value = c.k; return o; }));
    $("sort").value = S.sort;
    const c = col(S.sort), numeric = c.cls.includes("num");
    $("dir").textContent = custom ? (S.desc ? "Last first" : "#1 first") : ["released", "added"].includes(S.sort) ? (S.desc ? "Newest first" : "Oldest first") : numeric || S.sort === "move" ? (S.desc ? "High to low" : "Low to high") : S.desc ? "Z to A" : "A to Z";
    $("dir").setAttribute("aria-label", `Order: ${$("dir").textContent}. Click to reverse.`);
  }
  $("sort").addEventListener("change", (e) => setSort(e.target.value));
  $("dir").addEventListener("click", () => setSort(S.sort, !S.desc));
  $("q").addEventListener("input", (e) => { S.q = e.target.value; renderTable(); });

  // ---------- column picker ----------
  function renderCols() {
    const save = () => { store.set("songs-cols-" + layout(), JSON.stringify(S.on)); renderTable(); };
    const items = COLS.filter((c) => !c.fixed).map((c) => {
      const ok = hasData(c), l = h("label", ok ? "" : "off"), i = h("input"); i.type = "checkbox"; i.checked = isOn(c); i.disabled = !ok;
      i.onchange = () => { S.on[c.k] = i.checked; save(); };
      l.append(i, document.createTextNode(c.label)); if (!ok) l.append(h("small", null, "no data yet")); return l;
    });
    const foot = h("div", "cols-foot"), mk = (t, fn) => { const b = h("button", "linkish", t); b.type = "button"; b.onclick = () => { fn(); save(); renderCols(); }; return b; };
    foot.append(mk("Show all", () => COLS.forEach((c) => { S.on[c.k] = true; })), mk("Reset", () => { S.on = {}; }));
    $("cols").replaceChildren(...items, foot);
  }
  const openCols = (on) => { if (on) renderCols(); $("cols").hidden = !on; $("cols-btn").setAttribute("aria-expanded", String(on)); };
  $("cols-btn").addEventListener("click", () => openCols($("cols").hidden));
  document.addEventListener("pointerdown", (e) => { if (!e.target.closest(".cols-wrap")) openCols(false); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !$("cols").hidden) { openCols(false); $("cols-btn").focus(); } });
  narrowMq.addEventListener("change", () => { loadCols(); openCols(false); if (S.data) renderTable(); });

  // ---------- what changed since the previous update ----------
  function renderChanges() {
    const box = $("changes"), prev = S.si > 0 ? S.list.snaps[S.si - 1] : null;
    box.hidden = !prev; box.open = false; if (!prev) return;
    const ids = new Set(snap().ids), was = new Set(prev.ids), T = S.data.tracks;
    const added = rows.filter((t) => !was.has(t.id)), cut = prev.ids.filter((i) => !ids.has(i)).map((i) => ({ ...T[i], id: i }));
    const moved = rows.filter((t) => t.move != null && Math.abs(t.move) > MOVE_MIN).sort((a, b) => Math.abs(b.move) - Math.abs(a.move));
    const group = (name, list, mark) => {
      const d = h("div"), ul = h("ul"); d.append(h("h3", null, `${name} (${list.length})`), ul);
      list.forEach((t) => { const li = h("li"); if (mark) li.append(badge(t)); li.append(document.createTextNode(`${t.title} by ${t.artist}`)); ul.append(li); });
      if (!list.length) ul.append(h("li", null, "None")); return d;
    };
    const grid = h("div", "changes-grid"); grid.append(group("Added", added), group("Cut", cut), group("Moved more than 5 places", moved, true));
    box.replaceChildren(h("summary", null, `Since ${fmtDate(prev.date)}: ${added.length} added, ${cut.length} cut, ${moved.length} big ${moved.length === 1 ? "move" : "moves"}`), grid);
  }

  // ---------- page ----------
  function remember() {
    const u = new URL(location), p = u.searchParams, put = (k, v) => (v ? p.set(k, v) : p.delete(k));
    put("list", S.list !== S.data.lists[0] && S.list.key); put("snap", S.si !== S.list.snaps.length - 1 && snap().date);
    put("sort", S.sort !== "rank" && S.sort); put("desc", S.sort !== "rank" && S.desc !== !!col(S.sort).desc && (S.desc ? "1" : "0"));
    history.replaceState(null, "", u);
  }
  function render() {
    computeRows(); const sn = snap(), L = S.list, main = L === S.data.lists[0], n = sn.ids.length;
    $("title").replaceChildren(document.createTextNode(main ? "Best songs of " : L.name)); if (main) $("title").append(h("em", null, String(S.data.year)));
    document.title = main ? `Andy Charlie's best songs of ${S.data.year}` : `${L.name} · Andy Charlie's songs`;
    const latest = S.si === L.snaps.length - 1;
    const about = !sn.ranked ? `${plural(n, "track")}, in playlist order.`
      : sn.ranked < n ? `${plural(n, "track")} in the running, with the top ${sn.ranked} ranked so far.` : `All ${n} tracks, ranked.`;
    $("lede").textContent = `${about} ${latest ? "Last updated" : "This is an earlier version, from"} ${fmtLong(sn.date)}.`;
    $("open").hidden = !L.spotify; $("open").href = `https://open.spotify.com/playlist/${L.spotify}`;
    $("private").hidden = !L.private;
    $("snap-ctl").hidden = L.snaps.length < 2;
    $("snap").replaceChildren(...L.snaps.map((s, i) => { const o = h("option", null, fmtLong(s.date)); o.value = i; return o; }).reverse());
    $("snap").value = String(S.si); $("snap-prev").disabled = S.si === 0; $("snap-next").disabled = latest;
    $("lists").hidden = S.data.lists.length < 2;
    $("lists").replaceChildren(...S.data.lists.map((l) => { const b = h("button", null, l.name); b.type = "button"; b.setAttribute("aria-pressed", String(l === L)); b.onclick = () => setList(l); return b; }));
    renderChanges(); renderTable(); if (!$("cols").hidden) renderCols();
  }
  function setList(l) { S.list = l; S.si = l.snaps.length - 1; remember(); render(); }
  function setSnap(i) { if (i < 0 || i >= S.list.snaps.length) return; S.si = i; remember(); render(); }
  $("snap").addEventListener("change", (e) => setSnap(+e.target.value));
  $("snap-prev").addEventListener("click", () => setSnap(S.si - 1));
  $("snap-next").addEventListener("click", () => setSnap(S.si + 1));

  async function init() {
    loadCols();
    const get = async (f) => { const r = await fetch(`data/${f}`, { cache: "no-cache" }); if (!r.ok) throw new Error(`${f}: ${r.status}`); return r.json(); };
    const { songs = [] } = await get("index.json");
    if (!songs.length) { $("lede").textContent = "Nothing here yet."; $("songs").hidden = true; return; }
    const y = songs.includes(+qs.get("year")) ? +qs.get("year") : songs[songs.length - 1];
    const d = S.data = await get(`songs-${y}.json`);
    S.list = d.lists.find((l) => l.key === qs.get("list")) || d.lists[0];
    const i = S.list.snaps.findIndex((s) => s.date === qs.get("snap")); S.si = i >= 0 ? i : S.list.snaps.length - 1;
    const c = col(qs.get("sort")); if (c && !c.nosort) { S.sort = c.k; S.desc = qs.has("desc") ? qs.get("desc") === "1" : !!c.desc; }
    const p = $("about-plays"), bits = [];
    if (d.myPlaysAsof) bits.push(`My plays are how many times I've streamed a track on Spotify for at least 30 seconds, through ${fmtLong(d.myPlaysAsof)}.`);
    if (d.lastfmAsof) bits.push(`Last.fm numbers cover only people who log their listening there, so they're far lower than Spotify's. Last checked ${fmtLong(d.lastfmAsof)}.`);
    p.hidden = !bits.length; if (bits.length) p.append(h("strong", null, "Plays. "), document.createTextNode(bits.join(" ")));
    $("foot").textContent = `Site built ${d.built.slice(0, 10)}.`;
    render();
  }
  init().catch((e) => { $("lede").textContent = "Couldn't load the songs. Try refreshing."; $("songs").hidden = true; console.error(e); });
})();
