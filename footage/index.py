"""The five-step pipeline: scrub, tag, meaning, story, faces.

Every step is recorded per file, so you can stop at any time and continue later.
"""
import io
import os
import shutil
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor

import numpy as np
from PIL import Image

from . import config, db, media, models, places

STEPS = ("scrub", "tag", "meaning", "story", "faces")


def scan(con, roots):
    """Find new, changed, and removed files. Returns (added, changed, missing)."""
    added = changed = gone = 0
    for root in roots:
        root = os.path.realpath(root)
        if not os.path.isdir(root):
            raise SystemExit(f"Not a folder: {root}")
        inside = root.rstrip(os.sep) + os.sep
        have = {r["path"]: r for r in con.execute(
            "SELECT id, path, size, mtime, missing FROM media WHERE substr(path,1,?)=?", (len(inside), inside))}
        seen = set()
        for path, kind in media.walk(root):
            try:
                s = os.stat(path)
            except OSError:
                continue
            seen.add(path)
            old = have.get(path)
            if old is None:
                con.execute("INSERT INTO media(path, folder, name, kind, size, mtime) VALUES(?,?,?,?,?,?)",
                            (path, os.path.dirname(path), os.path.basename(path), kind, s.st_size, s.st_mtime))
                added += 1
            elif old["size"] != s.st_size or abs(old["mtime"] - s.st_mtime) > 2:
                con.execute("""UPDATE media SET size=?, mtime=?, missing=0, error=NULL,
                    scrub=0, tag=0, meaning=0, story=0, faces=0 WHERE id=?""", (s.st_size, s.st_mtime, old["id"]))
                changed += 1
            elif old["missing"]:
                con.execute("UPDATE media SET missing=0 WHERE id=?", (old["id"],))
            if (added + changed) % 2000 == 1999:
                con.commit()
        if not seen and have:
            print(f"{root} is empty but was indexed before. Is the drive mounted? Leaving its index alone.")
            continue
        for path in have.keys() - seen:
            if not have[path]["missing"]:
                con.execute("UPDATE media SET missing=1 WHERE id=?", (have[path]["id"],))
                gone += 1
    con.commit()
    return added, changed, gone


def _thumb_dir(mid):
    return config.HOME / "thumbs" / str(mid // 1000) / str(mid)


def _save_scrub(con, m, meta, frames):
    mid = m["id"]
    d = _thumb_dir(mid)
    if con.execute("DELETE FROM frames WHERE media_id=?", (mid,)).rowcount:
        db.bump(con, "vec_reset")
    shutil.rmtree(d, ignore_errors=True)
    d.mkdir(parents=True)
    for i, (t, jpg) in enumerate(frames):
        f = d / f"{i}.jpg"
        f.write_bytes(jpg)
        con.execute("INSERT INTO frames(media_id, t, file) VALUES(?,?,?)", (mid, t, str(f.relative_to(config.HOME))))
    con.execute("""UPDATE media SET taken=?, taken_src=?, camera=?, width=?, height=?, duration=?, screenshot=?,
                   scrub=1, error=NULL WHERE id=?""",
                (meta["taken"], meta["taken_src"], meta.get("camera"), meta["width"], meta["height"],
                 meta.get("duration"), meta["screenshot"], mid))
    if "lat" in meta:
        con.execute("""UPDATE media SET lat=?, lon=?, loc_src='gps', loc_from=NULL, loc_gap=NULL, place=NULL
                       WHERE id=? AND loc_src IS NOT 'manual'""", (meta["lat"], meta["lon"], mid))


def load_frames(con, mid):
    return [(r["id"], r["t"], Image.open(config.HOME / r["file"]).convert("RGB"))
            for r in con.execute("SELECT id, t, file FROM frames WHERE media_id=? ORDER BY t", (mid,))]


def _set_tags(con, mid, kind, tags):
    con.execute("DELETE FROM tags WHERE media_id=? AND type=?", (mid, kind))
    con.executemany("INSERT OR IGNORE INTO tags VALUES(?,?,?,?)", [(mid, kind, n, s) for n, s in tags])


class People:
    """Groups faces as they arrive. Naming two groups the same merges them."""

    def __init__(self, con, match):
        self.con, self.match, self.ids, self.sums = con, match, [], []
        groups = {}
        for r in con.execute("SELECT person_id, emb FROM facelist WHERE person_id IS NOT NULL"):
            groups.setdefault(r[0], []).append(np.frombuffer(r[1], np.float32))
        for pid, es in groups.items():
            self.ids.append(pid)
            self.sums.append(np.sum(es, 0))

    def assign(self, emb, reliable):
        if self.ids:
            c = np.stack(self.sums)
            sim = c @ emb / np.linalg.norm(c, axis=1)
            i = int(sim.argmax())
            if sim[i] >= self.match:
                if reliable:
                    self.sums[i] = self.sums[i] + emb
                return self.ids[i]
        if not reliable:
            return None  # too poor to start a new person
        pid = self.con.execute("INSERT INTO people(name) VALUES(NULL)").lastrowid
        self.ids.append(pid)
        self.sums.append(emb.copy())
        return pid

    def tidy(self, limit=0.6):
        """Merge groups that drifted together, keeping names."""
        names = dict(self.con.execute("SELECT id, name FROM people").fetchall())
        while len(self.ids) > 1:
            c = np.stack(self.sums)
            c = c / np.linalg.norm(c, axis=1, keepdims=True)
            s = np.triu(c @ c.T, 1)
            for i, j in zip(*np.nonzero(s)):
                if names.get(self.ids[i]) and names.get(self.ids[j]):
                    s[i, j] = 0
            i, j = np.unravel_index(s.argmax(), s.shape)
            if s[i, j] < limit:
                break
            if names.get(self.ids[j]):
                i, j = j, i
            merge_people(self.con, self.ids[j], self.ids[i])
            self.sums[i] = self.sums[i] + self.sums[j]
            del self.ids[j], self.sums[j]


def merge_people(con, src, dst):
    con.execute("UPDATE facelist SET person_id=? WHERE person_id=?", (dst, src))
    con.execute("DELETE FROM people WHERE id=?", (src,))


def _overlap(a, b):
    ix = max(0, min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0]))
    iy = max(0, min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1]))
    return ix * iy / (a[2] * a[3] + b[2] * b[3] - ix * iy + 1e-9)


def find_faces(finder, m, frames, max_full=8):
    """Faces in the thumbnails, looking again at full quality when a face is too soft."""
    out, full = [], 0
    for fid, t, im in frames:
        faces = finder.find(im)
        soft = [f for f in faces if f["px"] < 80 or f["sharp"] < 80]
        if soft and full < max_full:
            full += 1
            try:
                better = finder.find(media.frame_at(m["path"], m["kind"], t, 2560))
            except Exception:
                better = []
            for f in soft:
                b = max(better, key=lambda b: _overlap(f["box"], b["box"]), default=None)
                if b and _overlap(f["box"], b["box"]) > 0.3:
                    f.update(b, full=1)
        out += [(fid, f) for f in faces]
    return out


def run(roots, steps=STEPS, redo=(), limit=None, retry=False):
    cfg = config.load()
    con = db.connect()
    try:
        os.nice(10)
    except (AttributeError, OSError):
        pass
    if roots:
        a, c, g = scan(con, roots)
        print(f"Scan: {a} new, {c} changed, {g} missing")
        known = db.get_state(con, "roots", [])
        db.set_state(con, "roots", sorted(set(known) | {os.path.realpath(r) for r in roots}))
    for s in redo:
        con.execute(f"UPDATE media SET {s}=0")
    if retry:
        con.execute("UPDATE media SET error=NULL")
    if "meaning" in redo:
        con.execute("UPDATE frames SET emb=NULL")
        con.execute("DELETE FROM state WHERE key='siglip'")
        db.bump(con, "vec_reset")
    if "faces" in redo:
        con.execute("UPDATE facelist SET person_id=NULL WHERE person_id IN (SELECT id FROM people WHERE name IS NULL)")
        con.execute("DELETE FROM people WHERE name IS NULL")
    con.commit()
    used = db.get_state(con, "siglip")
    if used and used != cfg["siglip"]:
        raise SystemExit(f"The index was built with {used}. To switch models, run: footage index --redo meaning")

    want = [s for s in ("scrub", "tag", "meaning", "faces") if s in steps]
    if want:
        todo = con.execute(f"""SELECT * FROM media WHERE missing=0 AND error IS NULL
            AND ({' OR '.join(s + '=0' for s in want)}) ORDER BY mtime DESC {'LIMIT %d' % limit if limit else ''}""").fetchall()
        if todo:
            _main_pass(con, cfg, todo, set(want))
    n = places.update(con)
    if n:
        print(f"Updated {n} locations")
    if "story" in steps:
        _story_pass(con, cfg, limit)
    db.set_state(con, "progress", None)
    con.commit()
    bad = con.execute("SELECT COUNT(*) FROM media WHERE error IS NOT NULL AND missing=0").fetchone()[0]
    if bad:
        print(f"{bad} files couldn't be read. List them with: footage status")


def _progress(con, step, i, n, t0):
    left = (time.time() - t0) / i * (n - i)
    db.set_state(con, "progress", {"step": step, "done": i, "total": n, "left": left, "at": time.time()})
    if i == n or i % 10 == 0:
        print(f"{step}: {i}/{n}, about {left / 60:.0f} min left", flush=True)


def _main_pass(con, cfg, todo, want):
    sig = models.Siglip(cfg["siglip"]) if want & {"meaning", "tag"} else None
    finder = models.Faces() if "faces" in want else None
    people = People(con, cfg["face_match"]) if finder else None
    ears = None
    t0 = time.time()
    with ThreadPoolExecutor(cfg["decode_workers"]) as pool:
        ahead, it = deque(), iter(todo)

        def fill():
            while len(ahead) < cfg["decode_workers"] * 2 and (m := next(it, None)) is not None:
                need = not m["scrub"] and "scrub" in want
                ahead.append((m, pool.submit(media.scrub, m["path"], m["kind"], cfg) if need else None))

        fill()
        for i in range(1, len(todo) + 1):
            m, job = ahead.popleft()
            mid = m["id"]
            fill()
            try:
                if job:
                    _save_scrub(con, m, *job.result())
                elif not m["scrub"]:
                    continue
                frames = load_frames(con, mid)
                ims = [f[2] for f in frames]
                if not m["meaning"] and "meaning" in want:
                    emb = sig.images(ims)
                    con.executemany("UPDATE frames SET emb=? WHERE id=?",
                                    [(e.astype(np.float16).tobytes(), f[0]) for e, f in zip(emb, frames)])
                    con.execute("UPDATE media SET meaning=1 WHERE id=?", (mid,))
                    db.set_state(con, "siglip", cfg["siglip"])
                    db.bump(con, "vec_version")
                if not m["tag"] and "tag" in want:
                    rows = [r[0] for r in con.execute("SELECT emb FROM frames WHERE media_id=? ORDER BY t", (mid,))]
                    emb = np.stack([np.frombuffer(r, np.float16) for r in rows]).astype(np.float32) if all(rows) else sig.images(ims)
                    _set_tags(con, mid, "picture", sig.tags(emb))
                    if m["kind"] == "video" and (cfg["whisper"] or cfg["sounds"]):
                        try:
                            a = media.audio(m["path"])
                        except Exception as e:  # a bad audio track shouldn't hide the video
                            print(f"No audio from {m['path']}: {e}")
                            a = None
                        con.execute("DELETE FROM speech WHERE media_id=?", (mid,))
                        if a is not None:
                            ears = ears or models.Ears(cfg)
                            con.executemany("INSERT INTO speech VALUES(?,?,?)", [(mid, t, s) for t, s in ears.speech(a)])
                            _set_tags(con, mid, "sound", ears.sounds(a))
                    con.execute("UPDATE media SET tag=1 WHERE id=?", (mid,))
                if not m["faces"] and "faces" in want:
                    con.execute("DELETE FROM facelist WHERE media_id=?", (mid,))
                    for fid, f in find_faces(finder, m, frames):
                        ok = f["px"] >= 40 and f["sharp"] >= 25 and f["score"] >= 0.85
                        con.execute("""INSERT INTO facelist(media_id, frame_id, person_id, x, y, w, h, quality, full_quality, emb)
                                       VALUES(?,?,?,?,?,?,?,?,?,?)""",
                                    (mid, fid, people.assign(f["emb"], ok), *map(float, f["box"]),
                                     f["px"] * f["score"] * min(1, f["sharp"] / 100), f.get("full", 0), f["emb"].tobytes()))
                    con.execute("UPDATE media SET faces=1 WHERE id=?", (mid,))
                db.refresh_words(con, mid)
            except Exception as e:
                con.rollback()
                if finder:  # forget groups that the rollback removed
                    people = People(con, cfg["face_match"])
                con.execute("UPDATE media SET error=? WHERE id=?", (f"{type(e).__name__}: {e}"[:300], mid))
                print(f"Skipped {m['path']}: {e}", flush=True)
            _progress(con, "Indexing", i, len(todo), t0)
            con.commit()
    if people:
        people.tidy()
        con.execute("DELETE FROM people WHERE name IS NULL AND id NOT IN (SELECT person_id FROM facelist WHERE person_id IS NOT NULL)")
        con.commit()


def _story_pass(con, cfg, limit):
    kinds = "" if cfg["story_photos"] else "AND kind='video'"
    todo = con.execute(f"""SELECT * FROM media WHERE missing=0 AND error IS NULL AND scrub=1 AND story=0 {kinds}
                           ORDER BY taken DESC {'LIMIT %d' % limit if limit else ''}""").fetchall()
    if not todo:
        return
    teller = models.Story(cfg)
    why = teller.problem()
    if why:
        print(f"Story step skipped for {len(todo)} items: {why}")
        return
    t0 = time.time()
    failures = 0
    for i, m in enumerate(todo, 1):
        frames = load_frames(con, m["id"])
        pick = [frames[j] for j in np.unique(np.linspace(0, len(frames) - 1, min(12, len(frames))).astype(int))]
        try:
            sheet = models.collage([(f"{t:.0f}s" if m["kind"] == "video" else "", im) for _, t, im in pick])
            caption, actions, things = teller.tell(sheet, m["kind"])
            con.execute("UPDATE media SET caption=?, story=1 WHERE id=?", (caption, m["id"]))
            _set_tags(con, m["id"], "action", [(a, 1.0) for a in actions])
            _set_tags(con, m["id"], "detail", [(a, 1.0) for a in things])
            db.refresh_words(con, m["id"])
            failures = 0
        except Exception as e:  # leave story=0 so that the next run tries again
            print(f"No story for {m['path']}: {type(e).__name__}: {e}", flush=True)
            failures += 1
            if failures == 5:
                print("Stopping the story step after 5 failures in a row.")
                break
        _progress(con, "Story", i, len(todo), t0)
        con.commit()
