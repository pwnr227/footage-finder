"""Suggestions for tidying up: copies, near-identical shots, bad photos, and large videos.

It only ever suggests. Nothing here changes, moves, or deletes a library file.
"""
import hashlib
import os
import time

import cv2
import numpy as np

from . import config, db, media


def measure(path):
    """(perceptual hash, sharpness of the sharpest area, brightness, contrast) from a thumbnail."""
    g = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_GRAYSCALE)
    if g is None:
        return None
    s = cv2.resize(g, (9, 8), interpolation=cv2.INTER_AREA).astype(np.int16)
    bits = (s[:, 1:] > s[:, :-1]).ravel()
    h = int("".join("1" if b else "0" for b in bits), 2) - (1 << 63)  # fits SQLite's signed integers
    lap = cv2.Laplacian(cv2.GaussianBlur(g, (3, 3), 0), cv2.CV_32F)
    H, W = g.shape
    # A portrait with a soft background is sharp somewhere, so look at the sharpest of 16 areas.
    sharp = max(float(lap[y * H // 4:(y + 1) * H // 4, x * W // 4:(x + 1) * W // 4].var()) for y in range(4) for x in range(4))
    return h, sharp, float(g.mean()), float(g.std())


def measure_new(con, check=lambda: None):
    rows = con.execute("""SELECT m.id, f.file FROM media m JOIN frames f ON f.media_id=m.id
                          WHERE m.phash IS NULL AND m.kind='photo' AND m.missing=0 AND m.scrub=1""").fetchall()
    for i in range(0, len(rows), 200):
        check()
        out = []
        for r in rows[i:i + 200]:
            try:
                v = measure(config.HOME / r["file"])
            except OSError:
                v = None
            out.append((*(v or (0, None, None, None)), r["id"]))
        con.executemany("UPDATE media SET phash=?, sharp=?, bright=?, contrast=? WHERE id=?", out)
        con.commit()
    return len(rows)


BAD = "(m.kind='photo' AND m.screenshot=0 AND m.unreal IS NULL AND m.bad_ok=0 AND (m.sharp<20 OR m.bright<14 OR m.contrast<7))"


def _digest(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while b := f.read(1 << 20):
            h.update(b)
    return h.digest()


SAMPLE = 1 << 18
WHOLE = 8 << 20
DIGEST_VERSION = 2


def _fingerprint(path, size):
    """Identify a file without reading all of a long video: small files whole, others at 5 spots."""
    if size <= WHOLE:
        return _digest(path)
    h = hashlib.sha256(str(size).encode())
    with open(path, "rb") as f:
        for i in range(5):
            f.seek((size - SAMPLE) * i // 4)
            h.update(f.read(SAMPLE))
    return h.digest()


def exact_copies(con, check=lambda: None):
    """Fingerprint files that share their size with another file. Others can't be exact copies.

    check() is called before each file, and can raise to stop. Files that are only in the cloud are left for later.
    """
    if db.get_state(con, "digest_version") != DIGEST_VERSION:
        con.execute("UPDATE media SET digest=NULL WHERE size>?", (WHOLE,))
        db.set_state(con, "digest_version", DIGEST_VERSION)
        con.commit()
    rows = con.execute("""SELECT id, name, path FROM media WHERE missing=0 AND digest IS NULL AND size IN
        (SELECT size FROM media WHERE missing=0 GROUP BY size HAVING COUNT(*)>1)""").fetchall()
    said = time.time()
    for i, r in enumerate(rows, 1):
        check()
        try:
            st = os.stat(r["path"])
            if media.online_only(st):
                continue
            d = _fingerprint(r["path"], st.st_size)
        except OSError as e:
            print(f"Couldn't compare {r['name']}: {e.strerror or e}", flush=True)
            continue
        con.execute("UPDATE media SET digest=? WHERE id=?", (d, r["id"]))
        con.commit()
        if time.time() - said > 5:
            said = time.time()
            print(f"Comparing possible copies: {i} of {len(rows)}", flush=True)
    return len(rows)


class _Groups:
    def __init__(self):
        self.up = {}

    def find(self, x):
        self.up.setdefault(x, x)
        while self.up[x] != x:
            self.up[x] = self.up[self.up[x]]
            x = self.up[x]
        return x

    def join(self, a, b):
        self.up[self.find(a)] = self.find(b)

    def all(self):
        out = {}
        for x in self.up:
            out.setdefault(self.find(x), []).append(x)
        return [g for g in out.values() if len(g) > 1]


def _rows(con):
    return con.execute(f"""SELECT m.id, m.path, m.name, m.size, m.width, m.height, m.taken, m.taken_src, m.phash, m.sharp, m.camera,
        m.favorite, m.digest, m.kind, m.contrast FROM media m WHERE m.missing=0 AND m.scrub=1 AND m.group_ok=0 AND {db.visible(con)} ORDER BY m.taken, m.id""").fetchall()


def _best(rows):
    """Suggest keeping a favorite, then the most pixels, then the original with camera details, then the largest file."""
    return max(rows, key=lambda r: (r["favorite"], (r["width"] or 0) * (r["height"] or 0), bool(r["camera"]), r["size"] or 0, -r["id"]))["id"]


def duplicates(con):
    """Exact copies, plus smaller or recompressed versions of the same shot."""
    rows, g = _rows(con), _Groups()
    seen, looks = {}, {}
    for r in rows:
        if r["digest"]:
            if r["digest"] in seen:
                g.join(r["id"], seen[r["digest"]])
            seen[r["digest"]] = r["id"]
        # The same shot saved again keeps its look, shape, and time. Flat pictures all look alike, so skip those.
        if r["kind"] == "photo" and r["phash"] and (r["contrast"] or 0) > 12 and r["taken_src"] == "camera" and r["width"] and r["height"]:
            key = (int(r["taken"]), round(r["width"] / r["height"], 1))
            for other_id, other_hash, size in looks.get(key, ()):
                if bin((r["phash"] ^ other_hash) & (2**64 - 1)).count("1") <= 3 and size != (r["width"], r["height"], r["name"]):
                    g.join(r["id"], other_id)
            looks.setdefault(key, []).append((r["id"], r["phash"], (r["width"], r["height"], r["name"])))
    by = {r["id"]: r for r in rows}
    out = []
    for ids in g.all():
        ds = {by[i]["digest"] for i in ids}
        keep = _best([by[i] for i in ids])
        out.append({"ids": sorted(ids, key=lambda i: i != keep), "keep": keep, "exact": len(ds) == 1 and None not in ds,
                    "bytes": sum(by[i]["size"] or 0 for i in ids if i != keep)})
    return sorted(out, key=lambda x: -x["bytes"])


def similar_shots(con, window=20, close=0.93):
    """Photos taken within seconds of each other that show the same thing."""
    copies = {i for d in duplicates(con) for i in d["ids"] if i != d["keep"]}
    rows = [r for r in _rows(con) if r["kind"] == "photo" and r["taken_src"] in ("camera", "name") and r["id"] not in copies]
    g, by = _Groups(), {r["id"]: r for r in rows}
    vec = {}

    def v(i):
        if i not in vec:
            e = con.execute("SELECT emb FROM frames WHERE media_id=? AND emb IS NOT NULL", (i,)).fetchone()
            vec[i] = np.frombuffer(e[0], np.float16).astype(np.float32) if e else None
        return vec[i]

    for a, b in zip(rows, rows[1:]):
        if b["taken"] - a["taken"] <= window and v(a["id"]) is not None and v(b["id"]) is not None and float(v(a["id"]) @ v(b["id"])) >= close:
            g.join(a["id"], b["id"])
        vec.pop(a["id"], None)
    faces = dict(con.execute("SELECT media_id, SUM(quality) FROM facelist GROUP BY media_id").fetchall())
    out = []
    for ids in g.all():
        top = max(by[i]["sharp"] or 0 for i in ids) or 1
        face = max(faces.get(i) or 0 for i in ids) or 1
        keep = max(ids, key=lambda i: (by[i]["favorite"], (by[i]["sharp"] or 0) / top + (faces.get(i) or 0) / face))
        out.append({"ids": sorted(ids, key=lambda i: (i != keep, by[i]["taken"])), "keep": keep, "exact": False,
                    "bytes": sum(by[i]["size"] or 0 for i in ids if i != keep)})
    return sorted(out, key=lambda x: -by[x["keep"]]["taken"])


def export(files, folder, progress=lambda n: None):
    """Copy originals to a folder. Never replaces a file that's already there."""
    os.makedirs(folder, exist_ok=True)
    import shutil
    done, failed = 0, []
    for src in files:
        base, ext = os.path.splitext(os.path.basename(src))
        dest, n = os.path.join(folder, base + ext), 2
        try:
            while os.path.exists(dest):
                if os.path.getsize(dest) == os.path.getsize(src) and _digest(dest) == _digest(src):
                    break  # already copied earlier
                dest, n = os.path.join(folder, f"{base} ({n}){ext}"), n + 1
            else:
                shutil.copy2(src, dest + ".part")
                os.replace(dest + ".part", dest)
            done += 1
        except OSError as e:
            failed.append(f"{src}: {e.strerror or e}")
        progress(done + len(failed))
    return done, failed
