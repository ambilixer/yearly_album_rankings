"""Data handling for the songs page: playlists, tracks, plays, rank history.

Where things live (all under data/songs/):

    <year>/lists.csv                 the playlists (order, Spotify ID, public or not, how far it's ranked)
    <year>/tracks.csv                one row per track that has been on a public playlist
    <year>/<list key>/<date>.csv     the playlist's order on that date (at most one per day)
    .local/                          never committed (see .gitignore): private playlists in the same
                                     layout, the Spotify key, and listening history totals

A playlist that isn't public keeps its order and its tracks in .local/, so nothing about it
reaches GitHub. Making it public moves those files over.
"""
from __future__ import annotations

import base64
import csv
import hashlib
import io
import json
import re
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from datetime import date, datetime, timezone
from functools import wraps
from pathlib import Path

from rym import DATA, DATE_RE, TAGS, read_csv, write_csv

SONGS = DATA / "songs"
LOCAL = SONGS / ".local"
KEY_FILE = LOCAL / "spotify_key.json"
PLAYS_FILE = LOCAL / "plays.json"

LIST_COLS = ["key", "name", "spotify_id", "public", "ranked_through", "cutoff"]
TRACK_COLS = ["track_id", "title", "artist", "artist_main", "album", "released", "genre", "genre_src", "length_ms",
              "explicit", "label", "isrc", "added", "popularity", "art_url", "my_plays", "my_plays_asof", "edited"]
SNAP_COLS = ["pos", "track_id", "ranked", "artist", "title"]
EDITABLE = ("title", "artist", "album", "released", "genre", "art_url")
MIN_PLAY_MS = 30_000  # Spotify counts a stream after 30 seconds

# Column names used by the Exportify versions (exportify.app and exportify.net), lowercased
ALIASES = {
    "uri": ["track uri", "spotify uri", "uri"],
    "title": ["track name", "name"],
    "artist": ["artist name(s)", "artist name", "artists"],
    "artist_uris": ["artist uri(s)", "artist uri"],
    "album": ["album name", "album"],
    "album_artist": ["album artist name(s)", "album artist name"],
    "released": ["album release date", "release date"],
    "length_ms": ["track duration (ms)", "duration (ms)"],
    "explicit": ["explicit", "explicit?"],
    "popularity": ["popularity"],
    "isrc": ["isrc"],
    "added": ["added at"],
    "art_url": ["album image url"],
    "genres": ["artist genres", "genres", "album genres"],
    "label": ["label", "record label"],
}
TRACK_ID = re.compile(r"(?:spotify:track:|open\.spotify\.com/(?:intl-[a-z-]+/)?track/)([A-Za-z0-9]{22})")


_lock = threading.RLock()


def locked(fn):
    """The app can look things up and save edits at the same time. One writer at a time."""
    @wraps(fn)
    def inner(*a, **k):
        with _lock:
            return fn(*a, **k)
    return inner


# ---------- names ----------
def norm(s: str) -> str:
    s = "".join(c for c in unicodedata.normalize("NFKD", s or "") if not unicodedata.combining(c)).casefold()
    return " ".join(re.sub(r"[^\w]+", " ", s.replace("&", " and ")).split())


def norm_title(s: str) -> str:
    """Ignore 'feat.' credits, which differ between a single and its album version.
    Remix and live tags stay, since those are different recordings."""
    s = re.sub(r"[\(\[]\s*(?:feat|ft|featuring|with)\b\.?[^\)\]]*[\)\]]", " ", s or "", flags=re.I)
    s = re.sub(r"\s(?:feat|ft)\.\s.*$", " ", s, flags=re.I)
    return norm(s) or (s or "").strip().casefold()


def song_key(artist_main: str, title: str) -> str:
    return f"{norm(artist_main) or artist_main.strip().casefold()}|{norm_title(title)}"


# ---------- paths and files ----------
def base(year: int, public: bool) -> Path:
    return (SONGS if public else LOCAL) / str(year)


def years() -> list[int]:
    found = {int(p.name) for root in (SONGS, LOCAL) if root.is_dir() for p in root.iterdir()
             if p.is_dir() and p.name.isdigit()}
    return sorted(found)


def load_lists(year: int) -> list[dict]:
    """Public playlists first (in file order), then private ones."""
    out = []
    for public in (True, False):
        for r in read_csv(base(year, public) / "lists.csv"):
            out.append({"key": r["key"], "name": r["name"], "spotify_id": r["spotify_id"], "public": public,
                        "ranked_through": int(r["ranked_through"] or 0), "cutoff": int(r["cutoff"] or 0)})
    return out


def save_lists(year: int, lists: list[dict]) -> None:
    for public in (True, False):
        rows = [{**r, "public": "X" if public else ""} for r in lists if r["public"] is public]
        path = base(year, public) / "lists.csv"
        if rows or path.exists():
            write_csv(path, LIST_COLS, rows)


def snapshots(year: int, lst: dict) -> list[tuple[str, Path]]:
    d = base(year, lst["public"]) / lst["key"]
    if not d.is_dir():
        return []
    return sorted((DATE_RE.search(p.name).group(1), p) for p in d.glob("*.csv") if DATE_RE.search(p.name))


def load_tracks(year: int) -> dict[str, dict]:
    out = {}
    for public in (False, True):  # the public copy wins
        for r in read_csv(base(year, public) / "tracks.csv"):
            out[r["track_id"]] = r
    return out


def save_tracks(year: int, tracks: dict[str, dict], lists: list[dict]) -> None:
    """Tracks that have been on a public playlist go in the repo, the rest stay in .local."""
    shown = {r["track_id"] for lst in lists if lst["public"] for _, p in snapshots(year, lst) for r in read_csv(p)}
    order = sorted(tracks.values(), key=lambda t: (t["artist"].casefold(), t["title"].casefold(), t["track_id"]))
    for public in (True, False):
        rows = [t for t in order if (t["track_id"] in shown) is public]
        path = base(year, public) / "tracks.csv"
        if rows or path.exists():
            write_csv(path, TRACK_COLS, rows)


def edited(t: dict) -> set[str]:
    return set(filter(None, (t.get("edited") or "").split("|")))


# ---------- reading an export ----------
def _main_artist(artist: str, uris: str, album_artist: str) -> str:
    """The first credited artist. Names can contain commas (Tyler, The Creator), so lean on
    the other columns before splitting on one."""
    if ";" in artist:
        return artist.split(";")[0].strip()
    if uris and len(re.findall(r"spotify:artist:", uris)) == 1:
        return artist.strip()
    aa = album_artist.split(";")[0].strip()
    if aa and (artist == aa or artist.startswith(aa + ",")):
        return aa
    return re.split(r",(?!\s*the\s)", artist, maxsplit=1, flags=re.I)[0].strip()


def parse_export(raw: bytes) -> tuple[list[dict], list[str]]:
    """Read an Exportify CSV. Returns (tracks in playlist order, warnings)."""
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError("That isn't a UTF-8 CSV file. Use the file straight from Exportify, not a copy re-saved in Excel.") from None
    rows = list(csv.reader(io.StringIO(text)))
    if not rows:
        raise ValueError("That file is empty.")
    header = [h.strip().lower() for h in rows[0]]
    col = {f: next((header.index(a) for a in names if a in header), None) for f, names in ALIASES.items()}
    missing = [n for n in ("uri", "title", "artist", "album") if col[n] is None]
    if missing:
        raise ValueError(f"That doesn't look like an Exportify file (no {' or '.join(missing)} column).")

    out = []
    for raw_row in rows[1:]:
        get = lambda f: raw_row[col[f]].strip() if col[f] is not None and col[f] < len(raw_row) else ""  # noqa: B023,E731
        num = lambda f: str(int(float(get(f)))) if re.fullmatch(r"\d+(\.\d+)?", get(f)) else ""  # noqa: B023,E731
        artist, m = get("artist"), TRACK_ID.search(get("uri"))
        if not get("title"):
            continue
        out.append({
            "track_id": m.group(1) if m else "", "title": get("title"),
            "artist": ", ".join(p.strip() for p in artist.split(";")),
            "artist_main": _main_artist(artist, get("artist_uris"), get("album_artist")),
            "album": get("album"), "released": get("released"), "length_ms": num("length_ms"),
            "explicit": "X" if get("explicit").lower() in ("true", "yes", "1") else "", "label": get("label"),
            "isrc": get("isrc").upper(), "added": get("added")[:10], "popularity": num("popularity"),
            "art_url": get("art_url"), "genres": re.split(r"[;,|]", get("genres"))[0].strip().lower(),
        })
    return tidy(out)


def tidy(items: list[dict]) -> tuple[list[dict], list[str]]:
    """Drop repeats, and point out songs that are in the playlist in two versions."""
    out, warnings, seen, songs = [], [], {}, {}
    for it in items:
        if not it["track_id"]:  # local files in a playlist have no Spotify ID
            it["track_id"] = "local-" + hashlib.sha1(f"{it['artist']}|{it['title']}".encode()).hexdigest()[:12]
        tid, pos = it["track_id"], len(out) + 1
        if tid in seen:
            warnings.append(f"“{it['title']}” by {it['artist']} is in the playlist twice. Keeping the higher spot (#{seen[tid]}).")
            continue
        seen[tid] = pos
        k = song_key(it["artist_main"], it["title"])
        if k in songs:
            warnings.append(f"Two versions of “{it['title']}” by {it['artist_main']} are in the playlist (#{songs[k]} and #{pos}).")
        songs.setdefault(k, pos)
        out.append(it)
    if not out:
        raise ValueError("No tracks in that playlist.")
    return out, warnings


# ---------- Spotify ----------
def spotify_key() -> dict | None:
    return json.loads(KEY_FILE.read_text(encoding="utf-8")) if KEY_FILE.exists() else None


def _request(url: str, headers: dict, form: dict | None = None) -> dict:
    data = urllib.parse.urlencode(form).encode() if form else None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=headers), timeout=20) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            wait = e.headers.get("Retry-After", "") if e.headers else ""
            if e.code == 429 and attempt < 2 and (not wait.isdigit() or int(wait) <= 20):
                time.sleep(int(wait or 2) + 1)
                continue
            raise
    raise AssertionError("unreachable")


class Spotify:
    """Read-only access with the app's own key. No login, so it only sees playlists that
    aren't set to private on Spotify."""
    API = "https://api.spotify.com/v1"

    def __init__(self, key: dict | None = None):
        key = key or spotify_key()
        if not key:
            raise ValueError("Add your Spotify key first.")
        auth = base64.b64encode(f"{key['id']}:{key['secret']}".encode()).decode()
        try:
            res = _request("https://accounts.spotify.com/api/token", {"Authorization": f"Basic {auth}"}, {"grant_type": "client_credentials"})
        except urllib.error.HTTPError as e:
            if e.code in (400, 401):
                raise ValueError("Spotify didn't accept that Client ID and Secret.") from None
            raise ValueError(f"Spotify's sign-in had a problem ({e.code}). Try again in a minute.") from None
        except OSError:
            raise ValueError("Couldn't reach Spotify. Check your connection and try again.") from None
        self.head = {"Authorization": f"Bearer {res['access_token']}"}

    def get(self, path: str) -> dict:
        try:
            return _request(self.API + path, self.head)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                raise ValueError("Spotify can't find that playlist. If it's set to private on Spotify, this key can't see it.") from None
            if e.code == 429:
                raise ValueError("Spotify is limiting requests right now. Try again later.") from None
            try:
                msg = json.loads(e.read())["error"]["message"]
            except Exception:
                msg = "no reason given"
            raise ValueError(f"Spotify refused ({e.code}: {msg}). You can still use an Exportify file.") from None
        except OSError:
            raise ValueError("Couldn't reach Spotify. Check your connection and try again.") from None

    def optional(self, kind: str, ids: list[str], size: int) -> dict[str, dict]:
        """Extra details that Spotify doesn't promise to every key. Goes without if refused."""
        out = {}
        for i in range(0, len(ids), size):
            try:
                res = self.get(f"/{kind}?ids={','.join(ids[i:i + size])}")
            except ValueError:
                break
            out.update({x["id"]: x for x in res.get(kind) or [] if x})
        return out

    def playlist_name(self, pid: str) -> str:
        return self.get(f"/playlists/{pid}?fields=name").get("name", "")

    def playlist(self, pid: str) -> tuple[list[dict], list[str]]:
        rows, total = [], 1
        while len(rows) < total:
            page = self.get(f"/playlists/{pid}/items?limit=100&offset={len(rows)}")
            total = page.get("total") or 0
            if not page.get("items"):
                break
            rows += page["items"]
        if len(rows) < total:
            raise ValueError(f"Spotify sent only {len(rows)} of {total} tracks. Nothing was changed. Try again.")
        tracks, skipped = [], 0
        for r in rows:
            t = r.get("item") or r.get("track")
            if not t or not t.get("name") or t.get("type", "track") != "track":
                skipped += 1  # podcast episodes, and tracks Spotify has taken down
                continue
            tracks.append((r, t))
        uniq = lambda xs: list(dict.fromkeys(x for x in xs if x))  # noqa: E731
        artists = self.optional("artists", uniq(t["artists"][0].get("id") for _, t in tracks if t.get("artists")), 50)
        albums = self.optional("albums", uniq((t.get("album") or {}).get("id") for _, t in tracks), 20)
        items, warnings = tidy([self._item(r, t, artists, albums) for r, t in tracks])
        if skipped:
            warnings.append(f"Skipped {skipped} playlist {'entry' if skipped == 1 else 'entries'} with no track details (podcasts, or songs Spotify has taken down).")
        return items, warnings

    @staticmethod
    def _item(row: dict, t: dict, artists: dict, albums: dict) -> dict:
        names = [a["name"] for a in t.get("artists") or [] if a.get("name")]
        album = t.get("album") or {}
        images = sorted((i for i in album.get("images") or [] if i.get("url")), key=lambda i: abs((i.get("width") or 640) - 300))
        first = ((t.get("artists") or [{}])[0]).get("id")
        num = lambda v: "" if v is None else str(v)  # noqa: E731
        return {
            "track_id": "" if row.get("is_local") or not t.get("id") else t["id"], "title": t["name"], "artist": ", ".join(names),
            "artist_main": names[0] if names else "", "album": album.get("name") or "", "released": album.get("release_date") or "",
            "length_ms": num(t.get("duration_ms")), "explicit": "X" if t.get("explicit") else "",
            "label": albums.get(album.get("id"), {}).get("label") or "", "isrc": ((t.get("external_ids") or {}).get("isrc") or "").upper(),
            "added": (row.get("added_at") or "")[:10], "popularity": num(t.get("popularity")),
            "art_url": images[0]["url"] if images else "",
            "genres": ((artists.get(first) or {}).get("genres") or [""])[0].lower(),
        }


def save_spotify_key(cid: str, secret: str) -> None:
    key = {"id": cid.strip(), "secret": secret.strip()}
    if not key["id"] or not key["secret"]:
        raise ValueError("Paste both the Client ID and the Client Secret.")
    Spotify(key)  # only keep it if Spotify accepts it
    LOCAL.mkdir(parents=True, exist_ok=True)
    KEY_FILE.write_text(json.dumps(key), encoding="utf-8")


def parse_links(text: str, tracks: dict[str, dict]) -> tuple[list[dict], list[str]]:
    """A quicker way to re-sync the order: track links copied from the Spotify desktop app.
    Links carry no names, so every track has to be known already."""
    ids = list(dict.fromkeys(TRACK_ID.findall(text)))
    if not ids:
        raise ValueError("No Spotify track links in there. In the Spotify desktop app, click a track, press Ctrl+A, then Ctrl+C.")
    unknown = [i for i in ids if i not in tracks]
    if unknown:
        raise ValueError(f"{len(unknown)} of those {len(ids)} tracks are new, and links don't include names. Sync from Spotify or use an Exportify file this time.")
    return [{"track_id": i} for i in ids], []


# ---------- importing ----------
def album_genres() -> tuple[dict, dict]:
    """Genres already set in the album rankings, by artist + album and by artist."""
    by_album, by_artist = {}, {}
    for t in read_csv(TAGS):
        g = (t.get("genre") or "").strip()
        if g:
            by_album[(norm(t["artist"]), norm(t["album"]))] = g
            by_artist.setdefault(norm(t["artist"]), g)
    return by_album, by_artist


def prefill_genre(t: dict, exported: str, by_album: dict, by_artist: dict) -> None:
    if "genre" in edited(t):
        return
    a = norm(t["artist_main"])
    for value, src in ((by_album.get((a, norm(t["album"]))), "album"), (by_artist.get(a), "artist"), (exported, "spotify")):
        if value:
            t["genre"], t["genre_src"] = value, src
            return


def review(year: int, lst: dict, items: list[dict], warnings: list[str]) -> dict:
    """What an import would change, shown before anything is saved."""
    snaps = [s for s in snapshots(year, lst) if s[0] != date.today().isoformat()] or snapshots(year, lst)
    known = load_tracks(year)
    prev = read_csv(snaps[-1][1]) if snaps else []
    name = lambda i: next((f"{x['title']} by {x['artist']}" for x in (*items, known.get(i, {})) if x.get("title") and x.get("track_id") == i), i)  # noqa: E731
    now, before = [i["track_id"] for i in items], [r["track_id"] for r in prev]
    warnings = list(warnings)
    if before:
        kept = len(set(now) & set(before)) / len(before)
        if kept < 0.5:
            warnings.insert(0, f"Only {kept:.0%} of the tracks last saved for this playlist are in this file. Is it the right playlist?")
    best = None
    for other in load_lists(year):
        s = snapshots(year, other)
        if other["key"] == lst["key"] or not s:
            continue
        ids = {r["track_id"] for r in read_csv(s[-1][1])}
        if ids and len(ids & set(now)) / max(len(ids), len(now)) > 0.8:
            best = other["name"]
    if best:
        warnings.insert(0, f"This file is nearly identical to “{best}”. Is it the right playlist?")
    added = [name(i) for i in now if i not in set(before)] if prev else []
    cut = [name(i) for i in before if i not in set(now)]
    swapped = set(added) & set(cut)  # same song, other version (single and album)
    return {"list": lst["key"], "count": len(items), "first": not prev, "since": snaps[-1][0] if snaps else None,
            "added": [x for x in added if x not in swapped], "cut": [x for x in cut if x not in swapped],
            "top": [name(i) for i in now[:3]], "warnings": warnings}


@locked
def commit(year: int, key: str, items: list[dict], day: str | None = None) -> None:
    """Save the playlist's order for today, and add or refresh its tracks."""
    lists = load_lists(year)
    lst = next(x for x in lists if x["key"] == key)
    tracks = load_tracks(year)
    by_album, by_artist = album_genres()
    by_song = {song_key(t["artist_main"], t["title"]): t for t in tracks.values()}
    plays = load_plays()
    for it in items:
        if "title" not in it:  # pasted links: order only
            continue
        t = tracks.get(it["track_id"])
        if t is None:
            t = tracks[it["track_id"]] = {c: "" for c in TRACK_COLS} | {"track_id": it["track_id"]}
            twin = by_song.get(song_key(it["artist_main"], it["title"]))
            if twin and "genre" in edited(twin):  # the single was swapped for the album version
                t["genre"], t["genre_src"], t["edited"] = twin["genre"], twin["genre_src"], "genre"
        for f in ("title", "artist", "album", "released", "art_url"):
            if f not in edited(t) and it[f]:
                t[f] = it[f]
        for f in ("artist_main", "length_ms", "explicit", "label", "isrc", "popularity"):
            t[f] = it[f] or t[f]
        t["added"] = min(filter(None, (t["added"], it["added"])), default="")
        prefill_genre(t, it["genres"], by_album, by_artist)
        apply_plays(t, plays)
    write_snapshot(year, lst, [i["track_id"] for i in items], tracks, day or date.today().isoformat())
    save_tracks(year, tracks, lists)


def write_snapshot(year: int, lst: dict, ids: list[str], tracks: dict, day: str) -> None:
    n = lst["ranked_through"]
    write_csv(base(year, lst["public"]) / lst["key"] / f"{day}.csv", SNAP_COLS,
              [{"pos": i, "track_id": t, "ranked": "X" if i <= n else "", "artist": tracks[t]["artist"], "title": tracks[t]["title"]}
               for i, t in enumerate(ids, 1)])


@locked
def set_list(year: int, key: str, changes: dict) -> None:
    """Change a playlist's settings. A new 'ranked through' applies to the latest saved order."""
    lists = load_lists(year)
    lst = next(x for x in lists if x["key"] == key)
    tracks = load_tracks(year)
    if "name" in changes and changes["name"].strip():
        lst["name"] = changes["name"].strip()
    for f in ("ranked_through", "cutoff"):
        if f in changes:
            lst[f] = max(0, int(changes[f] or 0))
    if "public" in changes and bool(changes["public"]) is not lst["public"]:
        old = base(year, lst["public"]) / key
        lst["public"] = bool(changes["public"])
        new = base(year, lst["public"]) / key
        if old.is_dir():
            new.parent.mkdir(parents=True, exist_ok=True)
            old.rename(new)
    snaps = snapshots(year, lst)
    if "ranked_through" in changes and snaps:
        day, path = snaps[-1]
        write_snapshot(year, lst, [r["track_id"] for r in read_csv(path)], tracks, day)
    save_lists(year, lists)
    save_tracks(year, tracks, lists)


@locked
def add_list(year: int, name: str, link: str, public: bool = False, ranked_through: int = 0, cutoff: int = 0) -> dict:
    m = re.search(r"playlist[/:]([A-Za-z0-9]{22})", link or "")
    if not m:
        raise ValueError("Paste the playlist's Spotify link (Share, then Copy link to playlist).")
    lists = load_lists(year)
    if any(x["spotify_id"] == m.group(1) for x in lists):
        raise ValueError("That playlist is already here.")
    if not name.strip():
        name = Spotify().playlist_name(m.group(1)) if spotify_key() else ""
    if not name.strip():
        raise ValueError("Give the playlist a name.")
    stem = re.sub(r"[^a-z0-9]+", "-", norm(name)).strip("-") or "list"
    key = next(k for k in (stem, *(f"{stem}-{i}" for i in range(2, 99))) if k not in {x["key"] for x in lists})
    lst = {"key": key, "name": name.strip(), "spotify_id": m.group(1), "public": public,
           "ranked_through": ranked_through, "cutoff": cutoff}
    save_lists(year, lists + [lst])
    return lst


@locked
def edit_track(year: int, tid: str, changes: dict) -> dict:
    """A hand edit. Edited fields are left alone by later imports; clearing one hands it back."""
    tracks = load_tracks(year)
    t = tracks[tid]
    marks = edited(t)
    for f, v in changes.items():
        if f not in EDITABLE:
            continue
        v = " ".join(str(v).split())
        if f == "released" and v and not re.fullmatch(r"\d{4}(-\d{2}){0,2}", v):
            raise ValueError("Write the date as YYYY-MM-DD (or just YYYY-MM).")
        if f == "art_url" and v and not v.startswith("https://"):
            raise ValueError("The cover link has to start with https://.")
        if f in ("title", "artist") and not v:
            raise ValueError(f"The {f} can't be blank.")
        if v == t[f]:
            continue
        t[f] = v
        marks.add(f) if v else marks.discard(f)
        if f == "genre":
            t["genre_src"] = "me" if v else ""
    t["edited"] = "|".join(sorted(marks))
    save_tracks(year, tracks, load_lists(year))
    return t


# ---------- my plays (Spotify's listening history export) ----------
def read_history(name: str, raw: bytes) -> list[dict]:
    """Streams from one file: the .zip Spotify sends, or a single .json from it."""
    blobs = []
    if raw[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            blobs = [(n, z.read(n)) for n in z.namelist()
                     if n.endswith(".json") and re.search(r"(streaming_?history|endsong)", Path(n).name, re.I)]
    elif name.lower().endswith(".json"):
        blobs = [(name, raw)]
    out = []
    for _, b in blobs:
        data = json.loads(b.decode("utf-8-sig"))
        out += [r for r in data if isinstance(r, dict)] if isinstance(data, list) else []
    if not out:
        raise ValueError("No listening history in that file. Drop in the .zip from Spotify, or the Streaming_History_Audio .json files.")
    return out


def count_plays(rows: list[dict]) -> dict:
    """Totals per song and per track ID. Only these totals are kept, never the raw history."""
    songs, ids, last = {}, {}, ""
    for r in rows:
        ms = r.get("ms_played", r.get("msPlayed")) or 0
        title = r.get("master_metadata_track_name") or r.get("trackName")
        artist = r.get("master_metadata_album_artist_name") or r.get("artistName")
        when = str(r.get("ts") or r.get("endTime") or "")[:10]
        last = max(last, when)
        if not title or not artist or ms < MIN_PLAY_MS:
            continue
        k = song_key(artist, title)
        songs[k] = songs.get(k, 0) + 1
        m = TRACK_ID.search(r.get("spotify_track_uri") or "")
        if m:  # remember which song an ID belongs to, in case the names differ
            ids[m.group(1)] = k
    return {"asof": last, "songs": songs, "ids": ids}


def load_plays() -> dict | None:
    return json.loads(PLAYS_FILE.read_text(encoding="utf-8")) if PLAYS_FILE.exists() else None


def apply_plays(t: dict, plays: dict | None) -> None:
    if not plays:
        return
    k = song_key(t["artist_main"], t["title"])
    n = plays["songs"].get(k)
    if n is None:
        n = plays["songs"].get(plays["ids"].get(t["track_id"], ""), 0)
    t["my_plays"], t["my_plays_asof"] = str(n), plays["asof"]


@locked
def import_history(year: int, rows: list[dict]) -> dict:
    plays = count_plays(rows)
    LOCAL.mkdir(parents=True, exist_ok=True)
    PLAYS_FILE.write_text(json.dumps(plays, ensure_ascii=False), encoding="utf-8")
    tracks = load_tracks(year)
    for t in tracks.values():
        apply_plays(t, plays)
    save_tracks(year, tracks, load_lists(year))
    return {"asof": plays["asof"], "streams": sum(plays["songs"].values()), "tracks": len(tracks),
            "matched": sum(t["my_plays"] not in ("", "0") for t in tracks.values())}


# ---------- covers the import didn't include ----------
def missing_art(year: int) -> list[str]:
    return [i for i, t in load_tracks(year).items() if not t["art_url"]]


def look_up_art(year: int, tid: str, get_json) -> dict:
    """`get_json(url, pause)` returns None on failure."""
    art = find_art(load_tracks(year)[tid], get_json)
    with _lock:  # the lookup took a while, so start from what's saved now
        tracks = load_tracks(year)
        if art and not tracks[tid]["art_url"]:
            tracks[tid]["art_url"] = art
            save_tracks(year, tracks, load_lists(year))
    return tracks[tid]


def find_art(t: dict, get_json) -> str | None:
    if not t["track_id"].startswith("local-"):  # Spotify's public embed info needs no key
        u = urllib.parse.quote(f"https://open.spotify.com/track/{t['track_id']}", safe="")
        art = (get_json(f"https://open.spotify.com/oembed?url={u}", 0.2) or {}).get("thumbnail_url")
        if art:
            return art
    if t["isrc"]:
        d = get_json(f"https://api.deezer.com/track/isrc:{t['isrc']}", 0.2) or {}
        art = (d.get("album") or {}).get("cover_xl")
        if art and "/images/cover//" not in art:
            return art
    return None


# ---------- the page's data file ----------
def build_year(year: int) -> dict | None:
    lists, tracks = load_lists(year), load_tracks(year)
    out_lists, used = [], set()
    data = [(lst, [(d, read_csv(p)) for d, p in snapshots(year, lst)]) for lst in lists]
    data = [(lst, s) for lst, s in data if s]
    if not data:
        return None
    for _, snaps in data:
        for _, rows in snaps:
            for r in rows:
                if r["track_id"] not in tracks:
                    raise SystemExit(f"songs {year}: {r['artist']} - {r['title']} ({r['track_id']}) is missing from tracks.csv")
    for lst, snaps in data:
        # A single and its album version are one song, so its history carries over when one is
        # swapped for the other. The version on the playlist now is the one shown.
        latest = {r["track_id"] for r in snaps[-1][1]}
        by_song = {song_key(tracks[i]["artist_main"], tracks[i]["title"]): i for i in latest}
        out_snaps = []
        for d, rows in snaps:
            ids = [r["track_id"] for r in rows]
            if len(set(ids)) != len(ids) or [int(r["pos"]) for r in rows] != list(range(1, len(rows) + 1)):
                raise SystemExit(f"songs {year}: {lst['key']}/{d}.csv has a repeated track or a gap in its positions")
            order, n = [], sum(bool(r["ranked"]) for r in rows)
            for i in ids:
                j = i if i in latest else by_song.get(song_key(tracks[i]["artist_main"], tracks[i]["title"]), i)
                if j in ids and j != i:  # both versions were on the list that day
                    j = i
                order.append(j)
            used.update(order)
            out_snaps.append({"date": d, "ranked": n, "ids": order})
        out_lists.append({"key": lst["key"], "name": lst["name"], "spotify": lst["spotify_id"], "private": not lst["public"],
                          "cutoff": lst["cutoff"], "snaps": out_snaps})
    num = lambda v: int(v) if str(v).isdigit() else None  # noqa: E731
    out_tracks = {}
    for i in sorted(used):
        t = tracks[i]
        row = {"title": t["title"], "artist": t["artist"], "album": t["album"], "released": t["released"], "genre": t["genre"],
               "length": num(t["length_ms"]), "explicit": bool(t["explicit"]), "label": t["label"], "added": t["added"],
               "pop": num(t["popularity"]), "art": t["art_url"], "my": num(t["my_plays"])}
        out_tracks[i] = {k: v for k, v in row.items() if v is not None and v is not False and v != ""}  # keep zeros
    asof = lambda f: max((t[f] for i, t in tracks.items() if i in used and t[f]), default=None)  # noqa: E731
    return {"year": year, "built": datetime.now(timezone.utc).isoformat(timespec="seconds"), "lists": out_lists,
            "tracks": out_tracks, "myPlaysAsof": asof("my_plays_asof")}


def build(out: Path) -> list[int]:
    """Write site/data/songs-<year>.json for every year that has songs. Returns those years."""
    done = []
    for y in years():
        path = out / f"songs-{y}.json"
        data = build_year(y)
        if data is None:
            path.unlink(missing_ok=True)
            continue
        path.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        print(f"songs {y}: " + ", ".join(f"{x['name']} {len(x['snaps'][-1]['ids'])}{' (private)' if x['private'] else ''}" for x in data["lists"]))
        done.append(y)
    return done
