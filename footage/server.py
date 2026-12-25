"""Web app and JSON API."""
import base64
import io
import mimetypes
import os
import secrets
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path

from fastapi import Body, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import cleanup, clocks, config, dates, db, index, match, media, models, places, sorter
from .search import CARD, Search, named

STATIC = Path(__file__).parent / "static"


def create_app(password=None, picker=None):
    offline = config.load()["offline"]
    app = FastAPI(title="Footage Finder", docs_url=None, redoc_url=None)
    con = db.PerThread()
    find = app.state.search = Search(con)

    def warm_up():  # load the search model early, so that the first search is quick
        if db.get_state(con, "siglip"):
            find.query("warm up")
            if not index.is_running() and (sorter.pending(con) or places.pending(con) or cleanup.measure_new(con) or not db.get_state(con, "sorted_once")):
                # An index from an earlier version: sort it now, without analyzing anything again.
                with write:
                    sorter.label_topics(con, lambda: sorter.Topics(find.embed_all))
                    db.set_state(con, "sorted_once", True)
                    places.update(con)
                    sorter.update(con)

    app.state.warm_up = warm_up
    write = threading.RLock()
    decode = threading.BoundedSemaphore(3)
    proxying = threading.Lock()

    if password:
        want = password.encode()

        @app.middleware("http")
        async def auth(request: Request, call_next):
            head = request.headers.get("authorization", "")
            try:
                given = base64.b64decode(head[6:]).split(b":", 1)[1] if head[:6].lower() == "basic " else b""
            except (ValueError, IndexError):
                given = b""
            if not secrets.compare_digest(given, want):
                return Response("Password required", 401, {"WWW-Authenticate": 'Basic realm="Footage Finder"'})
            return await call_next(request)
    else:  # stops other websites from reaching a local, password-free server
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "testserver"])

    @app.middleware("http")
    async def same_site(request: Request, call_next):
        if request.method not in ("GET", "HEAD") and request.headers.get("sec-fetch-site", "same-origin") not in ("same-origin", "none"):
            return Response("Cross-site request refused", 403)
        return await call_next(request)

    if offline:  # the browser itself refuses to contact any other site
        @app.middleware("http")
        async def local_only(request: Request, call_next):
            r = await call_next(request)
            r.headers["Content-Security-Policy"] = ("default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
                                                    "form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
            r.headers["Referrer-Policy"] = "no-referrer"
            return r

    def item(mid):
        r = con.execute("SELECT * FROM media WHERE id=? AND missing=0", (mid,)).fetchone()
        if not r:
            raise HTTPException(404, "No such item")
        return r

    def cards(where, args=(), order="m.taken", limit=60):
        return find._covers([dict(r) for r in con.execute(
            f"SELECT {CARD} FROM media m WHERE m.missing=0 AND m.scrub=1 AND {where} ORDER BY {order} LIMIT {int(limit)}", args)])

    @app.get("/api/search")
    def search(q: str = "", kind: str | None = None, person: str | None = None, person_id: int | None = None,
               place: str | None = None, start: float | None = None, end: float | None = None, hidden: bool = False,
               favorite: bool = False, newest: bool = False, literal: bool = False, offset: int = 0, limit: int = 100,
               trip: int | None = None, why: str | None = None, event: int | None = None, album: int | None = None):
        return find.query(q, kind, person_id if person_id is not None else person, place, start, end, hidden, favorite,
                          newest, literal, offset, max(1, min(limit, 500)), trip, why, event, album)

    @app.get("/api/media/{mid}")
    def detail(mid: int):
        m = dict(item(mid))
        tags = {}
        for t in con.execute("SELECT type, name FROM tags WHERE media_id=? ORDER BY score DESC", (mid,)):
            tags.setdefault(t["type"], []).append(t["name"])
        m["tags"] = tags
        m["is_boring"] = bool(con.execute(f"SELECT {db.BORING} FROM media m WHERE id=?", (mid,)).fetchone()[0])
        m["speech"] = [dict(r) for r in con.execute("SELECT t, text FROM speech WHERE media_id=? ORDER BY t", (mid,))]
        m["frames"] = [dict(r) for r in con.execute("SELECT id, t FROM frames WHERE media_id=? ORDER BY t", (mid,))]
        m["people"] = [dict(r) for r in con.execute(
            """SELECT p.id, p.name, MIN(f.id) AS face FROM facelist f JOIN people p ON p.id=f.person_id
               WHERE f.media_id=? AND p.hidden=0 GROUP BY p.id ORDER BY COUNT(*) DESC""", (mid,))]
        if m["loc_from"]:
            src = con.execute("SELECT id, name FROM media WHERE id=?", (m["loc_from"],)).fetchone()
            m["loc_from"] = dict(src) if src else None
        m["camera_clock"] = clocks.of_item(con, mid)
        return m

    @app.get("/api/media/{mid}/around")
    def around(mid: int):
        m = item(mid)
        rows = cards("m.folder=? AND (m.id=? OR (" + db.visible(con) + "))", (m["folder"], mid), f"abs(m.taken - {float(m['taken'] or 0)})", 40)
        return {"folder": sorted(rows, key=lambda r: (r["taken"] or 0, r["id"])), "similar": find.similar(mid)}

    @app.post("/api/media/{mid}")
    def change(mid: int, body: dict = Body(...)):
        item(mid)
        with write:
            for k in ("favorite", "hidden"):
                if k in body:
                    con.execute(f"UPDATE media SET {k}=? WHERE id=?", (int(bool(body[k])), mid))
            if "boring" in body:
                con.execute("UPDATE media SET boring_user=? WHERE id=?", (int(bool(body["boring"])), mid))
            if "real" in body:
                con.execute("UPDATE media SET real_ok=? WHERE id=?", (int(bool(body["real"])), mid))
            if "keywords" in body:
                con.execute("DELETE FROM tags WHERE media_id=? AND type='keyword'", (mid,))
                con.executemany("INSERT OR IGNORE INTO tags VALUES(?,'keyword',?,1)",
                                [(mid, str(k).strip()[:80]) for k in body["keywords"] if str(k).strip()])
            loc = body.get("location")
            if loc == "wrong":
                con.execute("""UPDATE media SET loc_rejected=1, lat=NULL, lon=NULL, loc_src=NULL, loc_from=NULL,
                               loc_gap=NULL, place=NULL WHERE id=? AND loc_src!='gps'""", (mid,))
            elif loc == "right":
                con.execute("UPDATE media SET loc_src='manual', loc_from=NULL, loc_gap=NULL WHERE id=? AND loc_src='guess'", (mid,))
            elif isinstance(loc, list) and len(loc) == 2:
                lat, lon = float(loc[0]), (float(loc[1]) + 180) % 360 - 180
                if not -90 <= lat <= 90:
                    raise HTTPException(400, "Bad location")
                con.execute("""UPDATE media SET lat=?, lon=?, loc_src='manual', loc_from=NULL, loc_gap=NULL, place=NULL
                               WHERE id=?""", (lat, lon, mid))
            db.refresh_words(con, mid)
            if loc or "real" in body:
                places.update(con)
                sorter.update(con)
            con.commit()
        return detail(mid)

    @app.get("/api/map")
    def map_points(kind: str | None = None, guesses: bool = True, start: float | None = None, end: float | None = None):
        sql, args = "SELECT id, lat, lon, loc_src='guess' FROM media m WHERE lat IS NOT NULL AND missing=0 AND scrub=1 AND " + db.visible(con), []
        if kind in ("photo", "video"):
            sql, args = sql + " AND kind=?", [kind]
        if not guesses:
            sql += " AND loc_src!='guess'"
        if start is not None:
            sql, args = sql + " AND taken>=?", args + [start]
        if end is not None:
            sql, args = sql + " AND taken<?", args + [end]
        return [list(r) for r in con.execute(sql, args)]

    @app.post("/api/cards")
    def by_id(ids: list[int] = Body(...)):
        ids = ids[:300]
        return cards(f"m.id IN ({','.join('?' * len(ids))})", ids, "m.taken DESC", 300) if ids else []

    # --- People ---
    @app.get("/api/people")
    def people(hidden: bool = False):
        return [dict(r) for r in con.execute(
            """SELECT p.id, p.name, COUNT(DISTINCT f.media_id) AS items, COUNT(*) AS seen,
                 (SELECT id FROM facelist WHERE person_id=p.id ORDER BY quality DESC LIMIT 1) AS face
               FROM people p JOIN facelist f ON f.person_id=p.id JOIN media m ON m.id=f.media_id AND m.missing=0
               WHERE p.hidden=? GROUP BY p.id HAVING p.hidden OR p.name IS NOT NULL OR COUNT(*)>1 ORDER BY p.name IS NULL, items DESC, seen DESC LIMIT 500""", (int(hidden),))]

    @app.post("/api/people/{pid}/hidden")
    def hide_person(pid: int, body: dict = Body(...)):
        """Hide a person who isn't relevant. New photos of them stay hidden too."""
        with write:
            n = con.execute("UPDATE people SET hidden=? WHERE id=?", (int(bool(body.get("hidden"))), pid)).rowcount
            sorter.update_boring(con)
            con.commit()
        if not n:
            raise HTTPException(404, "No such person")
        return {"id": pid, "hidden": bool(body.get("hidden"))}

    @app.post("/api/people/{pid}")
    def name_person(pid: int, body: dict = Body(...)):
        name = str(body.get("name") or "").strip()[:80] or None
        with write:
            if not con.execute("SELECT 1 FROM people WHERE id=?", (pid,)).fetchone():
                raise HTTPException(404, "No such person")
            same = name and con.execute("SELECT id FROM people WHERE name=? COLLATE NOCASE AND id!=?", (name, pid)).fetchone()
            if same:
                from .index import merge_people
                merge_people(con, pid, same[0])
                con.execute("UPDATE people SET hidden=0 WHERE id=?", (same[0],))
                pid = same[0]
            else:
                con.execute("UPDATE people SET name=? WHERE id=?", (name, pid))
            for (mid,) in con.execute("SELECT DISTINCT media_id FROM facelist WHERE person_id=?", (pid,)).fetchall():
                db.refresh_words(con, mid)
            sorter.update_boring(con)
            con.commit()
        return {"id": pid, "name": name, "merged": bool(same)}

    # --- Events ---
    @app.get("/api/events")
    def events():
        out = []
        for e in con.execute("SELECT * FROM events WHERE dismissed=0 ORDER BY start DESC").fetchall():
            ids = [r[0] for r in con.execute(f"""SELECT m.id FROM media m WHERE event=? AND missing=0 AND scrub=1 AND {db.visible(con)}
                AND NOT {db.BORING} ORDER BY topic=? DESC, sharp DESC""", (e["id"], e["kind"]))]
            if ids:
                have = {c["id"]: c["frame"] for c in by_id(ids[:4])}
                out.append({**dict(e), "count": len(ids), "covers": [have[i] for i in ids[:4] if have.get(i)]})
        return out

    @app.post("/api/events/{eid}")
    def change_event(eid: int, body: dict = Body(...)):
        with write:
            if "name" in body:
                con.execute("UPDATE events SET name=? WHERE id=?", (str(body["name"] or "").strip()[:120] or None, eid))
            if "dismissed" in body:
                con.execute("UPDATE events SET dismissed=? WHERE id=?", (int(bool(body["dismissed"])), eid))
            con.commit()
        return {}

    # --- Albums ---
    @app.get("/api/albums")
    def albums():
        out = []
        for a in con.execute("""SELECT a.*, (SELECT COUNT(*) FROM album_items i JOIN media m ON m.id=i.media_id WHERE i.album_id=a.id AND m.missing=0) AS count
                                FROM albums a ORDER BY created DESC""").fetchall():
            ids = [r[0] for r in con.execute("SELECT media_id FROM album_items WHERE album_id=? LIMIT 4", (a["id"],))]
            out.append({**dict(a), "covers": [c["frame"] for c in by_id(ids) if c["frame"]]})
        return out

    @app.post("/api/albums")
    def new_album(body: dict = Body(...)):
        with write:
            aid = con.execute("INSERT INTO albums(name, created) VALUES(?,?)",
                              (str(body.get("name") or "").strip()[:120] or "New album", time.time())).lastrowid
            con.commit()
        return {"id": aid}

    @app.post("/api/albums/{aid}")
    def change_album(aid: int, body: dict = Body(...)):
        with write:
            if not con.execute("SELECT 1 FROM albums WHERE id=?", (aid,)).fetchone():
                raise HTTPException(404, "No such album")
            if name := str(body.get("name") or "").strip()[:120]:
                con.execute("UPDATE albums SET name=? WHERE id=?", (name, aid))
            con.executemany("INSERT OR IGNORE INTO album_items SELECT ?, id FROM media WHERE id=?", [(aid, int(i)) for i in body.get("add", [])])
            con.executemany("DELETE FROM album_items WHERE album_id=? AND media_id=?", [(aid, int(i)) for i in body.get("remove", [])])
            con.commit()
        return {}

    @app.delete("/api/albums/{aid}")
    def delete_album(aid: int):
        with write:
            con.execute("DELETE FROM albums WHERE id=?", (aid,))
            con.commit()
        return {}

    @app.post("/api/many")
    def many(body: dict = Body(...)):
        """Change several items at once."""
        sets = {"favorite": "favorite=?", "hidden": "hidden=?", "boring": "boring_user=?", "bad_ok": "bad_ok=?", "group_ok": "group_ok=?"}
        ids = [int(i) for i in body.get("ids", [])]
        day = None
        if "date" in body and body["date"] and (day := dates.parse(body["date"])) is None:
            raise HTTPException(400, "That date doesn't look right")
        with write:
            if "date" in body:
                for i in ids:
                    if day is None:  # back to automatic
                        con.execute("UPDATE media SET taken=file_date, taken_src='mtime' WHERE id=? AND taken_src='manual'", (i,))
                    else:  # keep the time of day if the picture has a believable one
                        con.execute(f"UPDATE media SET taken=? + CASE WHEN {dates.TRUSTED} THEN taken - 86400*CAST(taken/86400 AS INT) ELSE 43200 END, taken_src='manual' WHERE id=?",
                                    (day // 86400 * 86400, i))
                redate()
            for k, sql in sets.items():
                if k in body:
                    con.executemany(f"UPDATE media SET {sql} WHERE id=?", [(int(bool(body[k])), i) for i in ids])
            con.commit()
        return {"count": len(ids)}

    # --- Cameras with a wrong clock ---
    @app.get("/api/clocks")
    def clock_list(camera: str | None = None):
        return clocks.cameras(con) if camera is None else clocks.shots(con, camera)

    def redate(judge=False):
        dates.update(con)
        if judge:  # takes several seconds in a large library
            match.update(con)
        else:  # dates that the user corrected can be trusted right away
            con.execute("UPDATE media SET match=NULL WHERE match IS NOT NULL AND (taken_src='manual' OR taken!=clock)")
        places.update(con)
        sorter.update(con)

    @app.post("/api/clocks")
    def clock_fix(body: dict = Body(...)):
        """Shift a camera's pictures so that one of them gets the right time. The optional range uses the camera's own dates."""
        m = clocks.of_item(con, int(body["id"]))
        if not m:
            raise HTTPException(400, "This picture has no date from a camera")
        right = dates.parse(body.get("correct"))
        if right is None:
            raise HTTPException(400, "That date doesn't look right")
        lo, hi = (dates.wall(datetime.fromisoformat(body[k])) if body.get(k) else None for k in ("start", "end"))
        hi = hi and hi + dates.DAY  # the last day counts too
        if (lo is not None and m["clock"] < lo) or (hi is not None and m["clock"] >= hi):
            raise HTTPException(400, "The dates must include the picture you chose")
        with write:
            if lo is None and hi is None:  # replaces everything set before
                con.execute("DELETE FROM clock_fixes WHERE camera=?", (m["key"],))
            con.execute("INSERT INTO clock_fixes(camera, lo, hi, shift) VALUES(?,?,?,?)", (m["key"], lo, hi, right - m["clock"]))
            con.execute("UPDATE media SET taken_src='camera' WHERE id=? AND taken_src='manual'", (body["id"],))
            con.commit()
            redate()
        return {"ok": True}

    @app.delete("/api/clocks/{fid}")
    def clock_undo(fid: int):
        with write:
            con.execute("DELETE FROM clock_fixes WHERE id=?", (fid,))
            con.commit()
            redate(judge=True)
        return {"ok": True}

    # --- Cleanup ---
    @app.get("/api/cleanup/{what}")
    def tidy(what: str, offset: int = 0, limit: int = 40):
        size = lambda ids: dict(con.execute(f"SELECT id, size FROM media WHERE id IN ({','.join('?' * len(ids))})", ids).fetchall())
        if what in ("duplicates", "similar"):
            groups = cleanup.duplicates(con) if what == "duplicates" else cleanup.similar_shots(con)
            out = groups[offset:offset + limit]
            for g in out:
                have, sizes = {c["id"]: c for c in by_id(g["ids"])}, size(g["ids"])
                g["items"] = [{**have[i], "bytes": sizes[i]} for i in g.pop("ids") if i in have]
            return {"total": len(groups), "bytes": sum(g["bytes"] for g in groups), "groups": out}
        if what == "bad":
            where, order = f"{cleanup.BAD} AND {db.visible(con)}", "m.taken DESC"
        elif what == "large":
            where, order = "m.kind='video' AND m.hidden=0", "m.size DESC"
        else:
            raise HTTPException(404)
        total, amount = con.execute(f"SELECT COUNT(*), COALESCE(SUM(size),0) FROM media m WHERE missing=0 AND scrub=1 AND {where}").fetchone()
        rows = find._covers([dict(r) for r in con.execute(
            f"SELECT {CARD} FROM media m WHERE m.missing=0 AND m.scrub=1 AND {where} ORDER BY {order} LIMIT ? OFFSET ?", (max(1, min(limit, 300)), offset))])
        sizes = size([r["id"] for r in rows])
        return {"total": total, "bytes": amount, "items": [{**r, "bytes": sizes[r["id"]]} for r in rows]}

    # --- Vacations, boring pictures, and places ---
    @app.get("/api/trips")
    def trips():
        out = []
        for t in con.execute("SELECT * FROM trips ORDER BY start DESC").fetchall():
            ids = [r[0] for r in con.execute(f"""SELECT m.id FROM media m WHERE trip=? AND missing=0 AND scrub=1 AND {db.visible(con)}
                AND NOT {db.BORING} ORDER BY favorite DESC, topic='landscape' DESC, taken""", (t["id"],))]
            if ids:
                n = len(ids)
                pick = list(dict.fromkeys([ids[0], ids[n // 3], ids[2 * n // 3], ids[-1]]))
                have = {c["id"]: c["frame"] for c in by_id(pick)}
                out.append({**dict(t), "count": n, "covers": [have[i] for i in pick if have.get(i)]})
        return out

    @app.get("/api/named")
    def by_name(q: str = ""):
        """Albums, vacations, and events that match a search."""
        year = lambda t: time.strftime("%Y %B", time.gmtime(t))
        been = {}
        for r in con.execute("SELECT trip, place FROM media WHERE trip IS NOT NULL AND place!='' AND missing=0 GROUP BY trip, place HAVING COUNT(*)>=3"):
            been.setdefault(r["trip"], []).append(r["place"])
        rows = lambda sql: con.execute(sql).fetchall()
        texts = {"album": {r["id"]: r["name"] for r in rows("SELECT * FROM albums")},
                 "trip": {r["id"]: " ".join([r["title"], r["area"], year(r["start"]), year(r["end"]), *been.get(r["id"], [])]) for r in rows("SELECT * FROM trips")},
                 "event": {r["id"]: f"{r['name'] or ''} {r['kind']} {year(r['start'])}" for r in rows("SELECT * FROM events WHERE dismissed=0")}}
        out = []
        for kind, load in (("album", albums), ("trip", trips), ("event", events)):  # the covers take longer, so look at names first
            hits = set(named(q, [(t, i) for i, t in texts[kind].items()]))
            out += [{**x, "type": kind} for x in load() if x["id"] in hits] if hits else []
        return out

    @app.get("/api/trips/{tid}")
    def trip(tid: int):
        t = con.execute("SELECT * FROM trips WHERE id=?", (tid,)).fetchone()
        if not t:
            raise HTTPException(404, "No such trip")
        rows = con.execute(f"""SELECT m.id, m.place FROM media m WHERE trip=? AND missing=0 AND scrub=1 AND {db.visible(con)}
                               AND NOT {db.BORING} ORDER BY taken, id""", (tid,)).fetchall()
        return {**dict(t), "highlights": sorter.highlights(con, [r["id"] for r in rows]), "sections": [{"name": k, "ids": v} for k, v in sorter.trip_sections(rows).items()]}

    @app.post("/api/trips/{tid}")
    def change_trip(tid: int, body: dict = Body(...)):
        """Rename a trip, or say that it wasn't a vacation. Kept when trips are worked out again."""
        t = con.execute("SELECT * FROM trips WHERE id=?", (tid,)).fetchone()
        if not t:
            raise HTTPException(404, "No such trip")
        with write:
            for r in con.execute("SELECT rowid AS i, * FROM trip_rules").fetchall():
                if sorter._overlaps(t, r):
                    con.execute("DELETE FROM trip_rules WHERE rowid=?", (r["i"],))
            con.execute("INSERT INTO trip_rules VALUES(?,?,?,?)", (t["start"], t["end"], str(body.get("name") or "").strip()[:120] or None,
                                                                  int(bool(body.get("dismissed")))))
            sorter.update_trips(con)
            con.commit()
        return {}

    @app.get("/api/boring")
    def boring():
        return [dict(r) for r in con.execute(f"""SELECT COALESCE(boring, 'your choice') AS why, COUNT(*) AS n FROM media m
            WHERE missing=0 AND scrub=1 AND {db.visible(con)} AND {db.BORING} GROUP BY 1 ORDER BY n DESC""")]

    @app.get("/api/places")
    def spots():
        """Often-used spots, grouped by town, with what each one is marked as."""
        found = sorter.frequent_places(con)
        marks = [{**s, "kind": k} for k in ("home", "boring") for s in sorter.marked(con, k)]
        for p in found:
            p["covers"] = [c["frame"] for c in by_id(p.pop("samples")) if c["frame"]]
            p["town"] = places.gazetteer().name(p["lat"], p["lon"]) or f"{p['lat']:.2f}, {p['lon']:.2f}"
            near = [m for m in marks if sorter.km(p["lat"], p["lon"], m["lat"], m["lon"]) < sorter.PLACE_KM]
            p["mark"] = min(near, key=lambda m: float(sorter.km(p["lat"], p["lon"], m["lat"], m["lon"])), default=None)
        listed = {p["mark"]["id"] for p in found if p["mark"]}
        for m in marks:
            if m["id"] not in listed:
                found.append({"lat": m["lat"], "lon": m["lon"], "items": 0, "days": 0, "workday": False, "covers": [], "mark": m,
                              "town": places.gazetteer().name(m["lat"], m["lon"]) or m["name"]})
        towns = {}
        for p in found:
            towns.setdefault(p["town"], []).append(p)
        return {"towns": [{"name": t, "spots": ps} for t, ps in towns.items()], "home_marked": any(m["kind"] == "home" for m in marks),
                "home_guess": db.get_state(con, "home_guess")}

    @app.post("/api/places")
    def mark(body: dict = Body(...)):
        """Mark one or more spots. Names are filled in, so nobody has to type them."""
        kind = body.get("kind")
        if kind not in ("home", "boring", None):
            raise HTTPException(400, "Unknown kind of place")
        with write:
            for p in body["spots"]:
                lat, lon = float(p["lat"]), float(p["lon"])
                for s in sorter.marked(con, "home") + sorter.marked(con, "boring"):
                    if sorter.km(lat, lon, s["lat"], s["lon"]) < sorter.PLACE_KM:
                        con.execute("DELETE FROM spots WHERE id=?", (s["id"],))
                if kind:
                    town = sorter.split(places.gazetteer().name(lat, lon))[0]
                    con.execute("INSERT INTO spots(kind, name, lat, lon) VALUES(?,?,?,?)",
                                (kind, "home" if kind == "home" else f"a place in {town}" if town else "a boring place", lat, lon))
            sorter.update(con)
        return {}

    @app.post("/api/places/{sid}")
    def rename_place(sid: int, body: dict = Body(...)):
        name = str(body.get("name") or "").strip()[:60]
        with write:
            con.execute("UPDATE spots SET name=? WHERE id=? AND ?!=''", (name, sid, name))
            sorter.update(con)
        return {}

    # --- Pins ---
    @app.get("/api/pins")
    def boards():
        out = []
        for b in con.execute("SELECT * FROM boards ORDER BY created DESC").fetchall():
            pins = con.execute("""SELECT p.t, p.note, p.media_id FROM pins p JOIN media m ON m.id=p.media_id
                                  WHERE board_id=? AND m.missing=0 ORDER BY p.rowid""", (b["id"],)).fetchall()
            have = {c["id"]: c for c in by_id([p["media_id"] for p in pins])}
            items = []
            for p in pins:
                if c := have.get(p["media_id"]):
                    fr = con.execute("SELECT id FROM frames WHERE media_id=? ORDER BY abs(t-?) LIMIT 1", (c["id"], p["t"])).fetchone()
                    items.append({**c, "t": p["t"], "note": p["note"], "frame": fr["id"] if fr else c["frame"]})
            out.append({"id": b["id"], "title": b["title"], "created": b["created"], "items": items})
        return out

    @app.post("/api/pins")
    def pin(body: dict = Body(...)):
        title, items = str(body.get("title") or "Pinned").strip()[:200], body.get("items") or []
        with write:
            for i in items:
                item(int(i["id"]))
            bid = con.execute("INSERT INTO boards(title, created) VALUES(?,?)", (title, time.time())).lastrowid
            con.executemany("INSERT INTO pins VALUES(?,?,?,?)",
                            [(bid, int(i["id"]), float(i.get("t") or 0), str(i.get("note") or "")[:500]) for i in items])
            con.commit()
        return {"id": bid}

    @app.delete("/api/pins/{bid}")
    def unpin(bid: int):
        with write:
            con.execute("DELETE FROM boards WHERE id=?", (bid,))
            con.commit()
        return {}

    # --- Pictures and files ---
    forever = {"Cache-Control": "private, max-age=31536000, immutable"}

    def jpeg(im, q=88, headers=None):
        b = io.BytesIO()
        im.save(b, "JPEG", quality=q)
        return Response(b.getvalue(), media_type="image/jpeg", headers=headers)

    @app.get("/thumb/{fid}")
    def thumb(fid: int):
        r = con.execute("SELECT file FROM frames WHERE id=?", (fid,)).fetchone()
        if not r or not (config.HOME / r["file"]).exists():
            raise HTTPException(404)
        return FileResponse(config.HOME / r["file"], headers=forever)

    @app.get("/face/{face_id}")
    def face(face_id: int):
        r = con.execute("SELECT f.*, fr.file FROM facelist f JOIN frames fr ON fr.id=f.frame_id WHERE f.id=?", (face_id,)).fetchone()
        if not r:
            raise HTTPException(404)
        with models.Image.open(config.HOME / r["file"]) as im:
            W, H = im.size
            cx, cy, half = (r["x"] + r["w"] / 2) * W, (r["y"] + r["h"] / 2) * H, max(r["w"] * W, r["h"] * H) * 0.8
            crop = im.crop((round(cx - half), round(cy - half), round(cx + half), round(cy + half))).resize((240, 240))
            return jpeg(crop, headers=forever)

    @app.get("/file/{mid}")
    def original(mid: int, download: bool = False):
        m = item(mid)
        if not os.path.exists(m["path"]):
            raise HTTPException(404, "The file isn't reachable. Is the drive mounted?")
        return FileResponse(m["path"], media_type=mimetypes.guess_type(m["path"])[0] or "application/octet-stream",
                            filename=m["name"] if download else None)

    @app.get("/frame/{mid}")
    def frame(mid: int, t: float = 0, size: int = 1600):
        """A fresh frame from the original file, for photos the browser can't show and for close looks."""
        m = item(mid)
        with decode:
            try:
                return jpeg(media.frame_at(m["path"], m["kind"], max(0, t), max(64, min(size, 4096))))
            except Exception as e:
                raise HTTPException(422, f"Can't read that frame: {e}")

    @app.get("/proxy/{mid}")
    def proxy(mid: int):
        m = item(mid)
        dest = config.HOME / "proxies" / f"{mid}-{int(m['mtime'])}.mp4"
        with proxying:
            if not dest.exists():
                dest.parent.mkdir(exist_ok=True)
                try:
                    media.make_proxy(m["path"], dest)
                except Exception as e:
                    raise HTTPException(422, f"Can't convert this video: {e}")
        return FileResponse(dest, media_type="video/mp4")

    @app.get("/sheet/{mid}")
    def sheet(mid: int, start: float = 0, end: float | None = None, count: int = 12):
        """A labeled contact sheet of fresh frames from part of a video."""
        m = item(mid)
        count = max(1, min(count, 16))
        end = min(end if end is not None else 1e9, m["duration"] or 0)
        start = max(0, min(start, end))
        times = [start + (end - start) * i / max(1, count - 1) for i in range(count)] if m["kind"] == "video" else [0]
        if m["kind"] == "video":
            times[-1] = min(times[-1], max(start, (m["duration"] or 0) - 0.2))
        with decode:
            try:
                if m["kind"] == "photo":
                    return jpeg(media.frame_at(m["path"], "photo", 0, 1280))
                ims = []
                with media.Video(m["path"]) as v:
                    for t in times:
                        if r := v.at(t):
                            ims.append((f"{r[0]:.1f}s", v.image(r[1], 512)))
            except Exception as e:
                raise HTTPException(422, f"Can't read frames: {e}")
        if not ims:
            raise HTTPException(422, "No frames could be read")
        return jpeg(models.collage(ims), 80)

    @app.get("/api/status")
    def status():
        r = dict(con.execute("""SELECT COUNT(*) AS total, SUM(kind='photo') AS photos, SUM(kind='video') AS videos,
              SUM(scrub) AS scrub, SUM(tag) AS tag, SUM(meaning) AS meaning, SUM(faces) AS faces,
              SUM(story AND kind='video') AS story, SUM(error IS NOT NULL) AS errors,
              MIN(taken) AS oldest, MAX(taken) AS newest FROM media WHERE missing=0""").fetchone())
        p = db.get_state(con, "progress")
        r["progress"] = p if p and time.time() - p["at"] < 600 and index.is_running() else None
        r["offline"] = offline
        r["boring_in_search"] = bool(db.get_state(con, "boring_in_search", False))
        r["hide_unreal"] = bool(db.get_state(con, "hide_unreal"))
        r["roots"] = db.get_state(con, "roots", [])
        return r

    from .setup import router
    setup = router(con, write, picker, find)
    app.state.runner = setup.runner
    app.state.check_for_new = setup.check_for_new
    app.include_router(setup)

    @app.exception_handler(sqlite3.OperationalError)
    async def busy(request, e):
        return JSONResponse({"detail": "The index is busy, so that wasn't saved. Try again in a moment."}, 503)

    @app.get("/")
    def home():
        return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})

    app.mount("/static", StaticFiles(directory=STATIC))
    return app
