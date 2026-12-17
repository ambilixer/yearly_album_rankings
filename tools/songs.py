"""The songs app. Run it from the repo folder:

    python tools/songs.py            # current year
    python tools/songs.py 2026

It pulls the latest from GitHub (fast-forward only), then opens http://localhost:8778 in your
browser. Sync your playlists from Spotify, fix genres, preview, publish. Private playlists, your
Spotify key and your listening history totals never reach GitHub: they're in data/songs/.local/,
which git ignores.
"""
from __future__ import annotations

import json
import sys
import threading
import traceback
import webbrowser
from datetime import date
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build  # noqa: E402
import enrich  # noqa: E402
import rank  # noqa: E402
import songcore as sc  # noqa: E402
from rym import read_csv  # noqa: E402

PORT = 8778
APP = Path(__file__).resolve().parent / "songs_app"
enrich.MAX_TRIES = 2  # someone is watching, so give up sooner than CI would


class Handler(rank.Handler):
    year = date.today().year
    sync = ""
    pending: dict = {}  # playlist key -> tracks read from an export, waiting for "Save"

    def local_request(self) -> bool:
        """Only this app's own page may talk to it, not another site open in the browser."""
        ok = {f"localhost:{PORT}", f"127.0.0.1:{PORT}"}
        origin = self.headers.get("Origin")
        return self.headers.get("Host") in ok and (not origin or urlparse(origin).netloc in ok)

    def state(self) -> dict:
        lists, latest = sc.load_lists(self.year), {}
        for x in lists:
            snaps = sc.snapshots(self.year, x)
            x["updated"] = snaps[-1][0] if snaps else None
            x["updates"] = len(snaps)
            x["ids"] = latest[x["key"]] = [r["track_id"] for r in read_csv(snaps[-1][1])] if snaps else []
        tracks = sc.load_tracks(self.year)
        shown = {i for ids in latest.values() for i in ids}
        by_album, by_artist = sc.album_genres()
        genres = {*by_album.values(), *by_artist.values(), *(t["genre"] for t in tracks.values())} - {""}
        plays = sc.load_plays()
        return {"year": self.year, "sync": Handler.sync, "lists": lists, "tracks": {i: tracks[i] for i in shown},
                "genres": sorted(genres, key=str.lower), "hasKey": bool(sc.spotify_key()),
                "todo": [i for i in sc.missing_art(self.year) if i in shown], "playsAsof": plays and plays["asof"]}

    def do_GET(self):
        if not self.local_request():
            return self.send(403, b"forbidden", "text/plain")
        p = unquote(urlparse(self.path).path)
        try:
            if p == "/api/state":
                return self.json(self.state())
            if p.startswith("/site/"):
                return self.static(rank.SITE, p[len("/site/"):])
            if p == "/base.css":  # shares the ranking app's look
                return self.static(rank.APP, "style.css")
            return self.static(APP, p.lstrip("/"))
        except Exception as e:
            traceback.print_exc()
            return self.json({"error": str(e)}, 500)

    def do_POST(self):
        if not self.local_request():
            return self.send(403, b"forbidden", "text/plain")
        url = urlparse(self.path)
        p, y = url.path, self.year
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        try:
            if p in ("/api/import", "/api/links", "/api/sync"):
                key = parse_qs(url.query)["list"][0]
                lst = next(x for x in sc.load_lists(y) if x["key"] == key)
                if p == "/api/sync":
                    items, warnings = sc.Spotify().playlist(lst["spotify_id"])
                elif p == "/api/import":
                    items, warnings = sc.parse_export(raw)
                else:
                    items, warnings = sc.parse_links(raw.decode("utf-8"), sc.load_tracks(y))
                self.pending[key] = items
                return self.json(sc.review(y, lst, items, warnings))
            if p == "/api/history":
                return self.json({"rows": self.add_history(raw)})
            body = json.loads(raw or b"{}")
            if p == "/api/commit":
                sc.commit(y, body["list"], self.pending.pop(body["list"]))
                return self.json(self.state())
            if p == "/api/cancel":
                self.pending.pop(body["list"], None)
                return self.json({"ok": True})
            if p == "/api/list":
                sc.set_list(y, body["key"], body["changes"])
                return self.json(self.state())
            if p == "/api/add-list":
                sc.add_list(y, body["name"], body["link"])
                return self.json(self.state())
            if p == "/api/track":
                return self.json(sc.edit_track(y, body["id"], body["changes"]))
            if p == "/api/spotify-key":
                sc.save_spotify_key(body["id"], body["secret"])
                return self.json(self.state())
            if p == "/api/lookup":
                fails = enrich.NET_FAILS
                t = sc.look_up_art(y, body["id"], enrich.get_json)
                return self.json({"track": t, "offline": enrich.NET_FAILS > fails})
            if p == "/api/history-done":
                rows, Handler.history = Handler.history, []
                return self.json(sc.import_history(y, rows))
            if p == "/api/preview":
                build.main([str(y)] if (build.RANKINGS / str(y)).is_dir() else [])
                return self.json({"ok": True})
            if p == "/api/publish":
                return self.json(self.publish())
            return self.json({"error": "unknown endpoint"}, 404)
        except (ValueError, SystemExit) as e:
            return self.json({"error": str(e)}, 400)
        except Exception as e:
            traceback.print_exc()
            return self.json({"error": f"{type(e).__name__}: {e}"}, 500)

    history: list = []  # streams read so far, when several .json files are dropped at once

    def add_history(self, raw: bytes) -> int:
        rows = sc.read_history(unquote(self.headers.get("X-Filename", "")), raw)
        Handler.history = Handler.history + rows
        return len(rows)

    def publish(self) -> dict:
        sc.build_year(self.year)  # stops here if anything is inconsistent
        log = []
        for cmd in (["git", "add", "-A", "data/songs"],
                    ["git", "commit", "-m", f"Songs update {date.today().isoformat()}", "--", "data/songs"],
                    ["git", "pull", "--rebase", "--autostash", "origin", "main"],
                    ["git", "push", "origin", "HEAD:main"]):
            code, out = rank.run(cmd)
            log.append(f"$ {' '.join(cmd)}\n{out}")
            if code and not (cmd[1] == "commit" and ("nothing to commit" in out or "nothing added" in out or "no changes added" in out)):
                return {"ok": False, "log": "\n\n".join(log)}
        return {"ok": True, "log": "\n\n".join(log)}


def main() -> None:
    years = [a for a in sys.argv[1:] if a.isdigit()]
    if years:
        Handler.year = int(years[0])
    if "--no-pull" not in sys.argv:
        Handler.sync = rank.sync_from_github()
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    url = f"http://localhost:{PORT}/"
    print(f"Songs app for {Handler.year} running at {url}  (Ctrl+C to stop)")
    if "--no-browser" not in sys.argv:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
