"""Web app and JSON API."""
import base64
import io
import mimetypes
import os
import secrets
import sqlite3
import threading
import time
from pathlib import Path

from fastapi import Body, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import config, db, media, models, places
from .search import CARD, Search

STATIC = Path(__file__).parent / "static"


def create_app(password=None, picker=None):
    offline = config.load()["offline"]
    app = FastAPI(title="Footage Finder", docs_url=None, redoc_url=None)
    con = db.PerThread()
    find = app.state.search = Search(con)

    def warm_up():  # load the search model early, so that the first search is quick
        if db.get_state(con, "siglip"):
            find.query("warm up")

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
               favorite: bool = False, newest: bool = False, literal: bool = False, offset: int = 0, limit: int = 100):
        return find.query(q, kind, person_id if person_id is not None else person, place, start, end, hidden, favorite,
                          newest, literal, offset, max(1, min(limit, 500)))

    @app.get("/api/media/{mid}")
    def detail(mid: int):
        m = dict(item(mid))
        tags = {}
        for t in con.execute("SELECT type, name FROM tags WHERE media_id=? ORDER BY score DESC", (mid,)):
            tags.setdefault(t["type"], []).append(t["name"])
        m["tags"] = tags
        m["speech"] = [dict(r) for r in con.execute("SELECT t, text FROM speech WHERE media_id=? ORDER BY t", (mid,))]
        m["frames"] = [dict(r) for r in con.execute("SELECT id, t FROM frames WHERE media_id=? ORDER BY t", (mid,))]
        m["people"] = [dict(r) for r in con.execute(
            """SELECT p.id, p.name, MIN(f.id) AS face FROM facelist f JOIN people p ON p.id=f.person_id
               WHERE f.media_id=? AND p.hidden=0 GROUP BY p.id ORDER BY COUNT(*) DESC""", (mid,))]
        if m["loc_from"]:
            src = con.execute("SELECT id, name FROM media WHERE id=?", (m["loc_from"],)).fetchone()
            m["loc_from"] = dict(src) if src else None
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
            con.commit()
        return {"id": pid, "name": name, "merged": bool(same)}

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
        r["progress"] = p if p and time.time() - p["at"] < 600 else None
        r["offline"] = offline
        r["hide_unreal"] = bool(db.get_state(con, "hide_unreal"))
        r["roots"] = db.get_state(con, "roots", [])
        return r

    from .setup import router
    setup = router(con, write, picker, find)
    app.state.runner = setup.runner
    app.include_router(setup)

    @app.exception_handler(sqlite3.OperationalError)
    async def busy(request, e):
        return JSONResponse({"detail": "The index is busy, so that wasn't saved. Try again in a moment."}, 503)

    @app.get("/")
    def home():
        return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})

    app.mount("/static", StaticFiles(directory=STATIC))
    return app
