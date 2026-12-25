"""Search by meaning, combined with keywords, people, places, and years."""
import re
import threading
import unicodedata

import numpy as np

from . import config, db, models

CARD = """m.id, m.name, m.kind, m.taken, m.duration, m.width, m.height, m.favorite, m.hidden, m.place, m.loc_src, m.unreal"""
STOP = set("a an the of in on at with and or to my is are was i me for from by".split())



def _words(text):
    plain = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    return re.findall(r"\w+", re.sub(r"['’]", "", plain)) or re.findall(r"\w+", (text or "").lower())


def named(q, items):
    """The albums, vacations, and events that contain every word of the search. items: [(text, item)]"""
    want = [w for w in _words(q) if w not in STOP and w not in ("album", "albums", "trip", "trips", "vacation", "vacations", "event", "photos", "pictures")]
    if not want:
        return []
    # The start of a word is enough while typing, but not for very short words.
    hit = lambda w, have: any(h == w or (len(w) > 2 and h.startswith(w)) for h in have)
    return [x for text, x in items for have in [set(_words(text))] if all(hit(w, have) for w in want)]


class Search:
    def __init__(self, con):
        self.con, self.lock = con, threading.RLock()
        self.model = None
        self.version = self.reset = None
        self.vecs = np.zeros((0, 1), np.float32)
        self.mid = self.fid = np.zeros(0, np.int64)
        self.t = np.zeros(0)

    def _embed(self, text):
        return self.embed_all([text])[0]

    def embed_all(self, texts):
        with self.lock:
            name = db.get_state(self.con, "siglip") or config.load()["siglip"]
            if self.model is None or name != self.name:  # the index can be rebuilt with another model
                self.name = name
                self.model = models.Siglip(name, text_only=True)
            return self.model.texts(texts)

    def refresh(self):
        """Load vectors that were added since the last search."""
        with self.lock:
            v, r = db.get_state(self.con, "vec_version", 0), db.get_state(self.con, "vec_reset", 0)
            if (v, r) == (self.version, self.reset):
                return
            if r != self.reset or not len(self.fid):
                rows = self.con.execute("SELECT id, media_id, t, emb FROM frames WHERE emb IS NOT NULL ORDER BY id")
                keep = None
            else:
                rows = self.con.execute("SELECT id, media_id, t, emb FROM frames WHERE emb IS NOT NULL AND id>? ORDER BY id",
                                        (int(self.fid[-1]),))
                keep = (self.fid, self.mid, self.t, self.vecs)
            fid, mid, t, chunks, buf = [], [], [], [], []
            for a, b, c, e in rows:
                fid.append(a), mid.append(b), t.append(c), buf.append(e)
                if len(buf) == 20000:
                    chunks.append(np.frombuffer(b"".join(buf), np.float16).reshape(len(buf), -1))
                    buf = []
            if buf:
                chunks.append(np.frombuffer(b"".join(buf), np.float16).reshape(len(buf), -1))
            new = (np.array(fid, np.int64), np.array(mid, np.int64), np.array(t, float),
                   np.concatenate(chunks) if chunks else np.zeros((0, 1), np.float16))
            if keep and len(new[0]):
                new = tuple(np.concatenate([k, n]) for k, n in zip(keep, new))
            elif keep:
                new = keep
            self.fid, self.mid, self.t, self.vecs = new
            self.version, self.reset = v, r

    def _nearest(self, q):
        """{media_id: (score, time, frame_id)} for the best frame of each item."""
        with self.lock:
            vecs, mid, t, fid = self.vecs, self.mid, self.t, self.fid
        if not len(mid) or vecs.shape[1] != len(q):
            return {}
        s = np.concatenate([vecs[i:i + 50000].astype(np.float32) @ q for i in range(0, len(mid), 50000)])
        order = np.argsort(-s)
        _, first = np.unique(mid[order], return_index=True)
        best = order[np.sort(first)]
        return {int(mid[i]): (float(s[i]), float(t[i]), int(fid[i])) for i in best}

    def understand(self, q):
        """Pull known people, places, and years out of a query. Returns (remaining text, filters)."""
        found, rest = [], f" {q} "

        def take(kind, value, pattern):
            nonlocal rest
            new = re.sub(rf"(?i)(?<!\w)(?:(?:in|at|from|near|of|with)\s+)?{pattern}(?!\w)", " ", rest)
            if new != rest:
                rest = new
                found.append({"type": kind, "value": value})

        for (n,) in self.con.execute("SELECT DISTINCT name FROM people WHERE name IS NOT NULL ORDER BY length(name) DESC").fetchall():
            take("person", n, re.escape(n) + r"(?:['’]s)?")
        parts = {p.strip() for (pl,) in self.con.execute("SELECT DISTINCT place FROM media WHERE place!=''") for p in pl.split(",")}
        for p in sorted(parts, key=len, reverse=True):
            if len(p) > 2 and not any(f["type"] == "place" for f in found):
                take("place", p, re.escape(p))
        for y in re.findall(r"(?<!\w)(?:19|20)\d\d(?!\w)", rest):
            take("year", y, y)
        return re.sub(r"\s+", " ", rest).strip(" ,.?!"), found

    def query(self, q="", kind=None, person=None, place=None, start=None, end=None, hidden=False, favorite=False,
              newest=False, literal=False, offset=0, limit=100, trip=None, why=None, event=None, album=None):
        self.refresh()
        text, found = (q.strip(), []) if literal else self.understand(q)
        where, args = ["m.missing=0", "m.scrub=1"], []

        def add(sql, *a):
            where.append(sql)
            args.extend(a)

        if not hidden:
            add("m.hidden=0" if kind in ("screenshot", "unreal") else db.visible(self.con))
        # Boring pictures stay in their tab. The user can let searches include them.
        searching = bool(text or found or person)
        if not hidden and not favorite and album is None and kind not in ("boring", "screenshot", "unreal") \
                and db.get_state(self.con, "sort_boring", True) and not (searching and db.get_state(self.con, "boring_in_search", False)):
            add(f"NOT {db.BORING}")
        if kind == "boring":
            add(db.BORING)
        if why:
            add("COALESCE(m.boring, 'your choice')=?", why)
        if kind in ("landscape", "animals", "food"):
            add("m.topic=?", kind)
        if event is not None:
            add("m.event=?", event)
        if album is not None:
            add("m.id IN (SELECT media_id FROM album_items WHERE album_id=?)", album)
        if trip is not None:
            add("m.trip=?", trip)
        if kind == "unreal":
            add(db.UNREAL)
        if favorite:
            add("m.favorite=1")
        if kind == "screenshot":
            add("m.screenshot=1")
        elif kind in ("photo", "video"):
            add("m.kind=? AND m.screenshot=0", kind)
        if start is not None:
            add("m.taken>=?", start)
        if end is not None:
            add("m.taken<?", end)
        names = [f["value"] for f in found if f["type"] == "person"] + ([person] if isinstance(person, str) and person else [])
        for n in names:
            add("m.id IN (SELECT f.media_id FROM facelist f JOIN people p ON p.id=f.person_id WHERE p.name=? COLLATE NOCASE)", n)
        if isinstance(person, int):
            add("m.id IN (SELECT media_id FROM facelist WHERE person_id=?)", person)
        for p in [f["value"] for f in found if f["type"] == "place"] + ([place] if place else []):
            add("instr(lower(m.place), lower(?))>0", p)
        years = [int(f["value"]) for f in found if f["type"] == "year"]
        if years:
            add("CAST(strftime('%Y', m.taken, 'unixepoch') AS INT) IN (" + ",".join("?" * len(years)) + ")", *years)
        sql = f"SELECT {CARD} FROM media m WHERE {' AND '.join(where)} ORDER BY m.taken DESC, m.id DESC"
        if not text:
            total = self.con.execute(f"SELECT COUNT(*) FROM media m WHERE {' AND '.join(where)}", args).fetchone()[0]
            rows = [dict(r) for r in self.con.execute(sql + " LIMIT ? OFFSET ?", (*args, limit, offset))]
            return {"items": self._covers(rows), "total": total, "filters": found}

        allowed = {r["id"]: dict(r) for r in self.con.execute(sql, args)}
        sem = {i: v for i, v in self._nearest(self._embed(text)).items() if i in allowed}
        exact = self._words(text)
        top = max((v[0] for v in sem.values()), default=0)
        cut = max(0.055, top * 0.6)
        scored = []
        for i, row in allowed.items():
            s, t, f = sem.get(i, (0, 0, None))
            if s >= cut or i in exact:
                row.update(score=round(s + (0.06 if i in exact else 0), 4), t=t, frame=f)
                scored.append(row)
        scored.sort(key=(lambda r: -(r["taken"] or 0)) if newest else (lambda r: -r["score"]))
        self._speech_times(text, scored[offset:offset + limit], exact)
        return {"items": self._covers(scored[offset:offset + limit]), "total": len(scored), "filters": found}

    def _words(self, text):
        words = [w for w in re.findall(r"\w+", text.lower()) if w not in STOP]
        if not words:
            return set()
        return {r[0] for r in self.con.execute("SELECT rowid FROM words WHERE words MATCH ?",
                                               (" ".join(f'"{w}"' for w in words),))}

    def _speech_times(self, text, rows, exact):
        """When the words were spoken, open the clip at that moment."""
        for r in rows:
            if r["id"] in exact and r["kind"] == "video":
                hit = self.con.execute("SELECT t, text FROM speech WHERE media_id=? AND instr(lower(text), lower(?)) LIMIT 1",
                                       (r["id"], text)).fetchone()
                if hit:
                    r.update(t=hit["t"], said=hit["text"], frame=None)

    def _covers(self, rows):
        for r in rows:
            fr = self.con.execute("SELECT id, t FROM frames WHERE media_id=? ORDER BY t", (r["id"],)).fetchall()
            r["frames"] = [f["id"] for f in fr[::max(1, -(-len(fr) // 24))]]
            if not r.get("frame"):
                t = r.get("t") or (r["duration"] or 0) * 0.3
                r["frame"] = min(fr, key=lambda f: abs(f["t"] - t))["id"] if fr else None
        return rows

    def similar(self, media_id, limit=24):
        self.refresh()
        with self.lock:
            v = self.vecs[self.mid == media_id].astype(np.float32)
        if not len(v):
            return []
        q = v.mean(0)
        near = self._nearest(q / np.linalg.norm(q))
        ids = [i for i in near if i != media_id][:limit * 2]
        rows = {r["id"]: dict(r) for r in self.con.execute(
            f"SELECT {CARD} FROM media m WHERE m.missing=0 AND {db.visible(self.con)} AND m.id IN ({','.join('?' * len(ids))})", ids)}
        out = [dict(rows[i], score=near[i][0], t=near[i][1], frame=near[i][2]) for i in ids if i in rows and near[i][0] > 0.6]
        return self._covers(out[:limit])
