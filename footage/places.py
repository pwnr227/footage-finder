"""Offline place names, and guessed locations for cameras without GPS."""
import bisect
import functools
import gzip
from pathlib import Path

import numpy as np

from . import dates, db, match

DAY = 86400
DATA = Path(__file__).parent / "data" / "places.tsv.gz"  # towns of 5,000 or more people, from GeoNames
VERSION = 2  # raise this when the place list changes, so that old names are replaced


class Gazetteer:
    def __init__(self):
        rows = [l.split("\t") for l in gzip.decompress(DATA.read_bytes()).decode("utf8").splitlines()]
        self.names = [r[3] for r in rows]
        # Roughly how far a town reaches, in km: about 8 for Portland, 31 for Tokyo, and 1 for a small town.
        self.reach = np.sqrt(np.array([float(r[2]) for r in rows])) * 0.01
        self.xyz = self._xyz(np.array([(float(r[0]), float(r[1])) for r in rows]))

    @staticmethod
    def _xyz(p):
        la, lo = np.radians(p[..., 0]), np.radians(p[..., 1])
        return np.stack([np.cos(la) * np.cos(lo), np.cos(la) * np.sin(lo), np.sin(la)], -1)

    def name(self, lat, lon):
        return self._name(round(lat, 3), round(lon, 3))  # about 100 m, so most lookups repeat

    @functools.lru_cache(maxsize=50000)
    def _name(self, lat, lon):
        """The town you'd say you were in. A big city wins over its own neighborhoods, but not over its suburbs."""
        km = 6371 * np.arccos(np.minimum(1.0, self.xyz @ self._xyz(np.array([lat, lon]))))
        i = int((km - self.reach).argmin())
        return self.names[i] if km[i] < 150 else None


@functools.cache
def gazetteer():
    return Gazetteer()


def pending(con):
    """True when some locations still need a name."""
    return db.get_state(con, "places_version") != VERSION or bool(
        con.execute("SELECT 1 FROM media WHERE lat IS NOT NULL AND place IS NULL LIMIT 1").fetchone())


def _km(a, b):
    la, lb = np.radians(a["lat"]), np.radians(b["lat"])
    h = np.sin((lb - la) / 2) ** 2 + np.cos(la) * np.cos(lb) * np.sin(np.radians(b["lon"] - a["lon"]) / 2) ** 2
    return 12742 * float(np.arcsin(np.sqrt(min(1, h))))


def closest(taken, known, times):
    """The item whose location to borrow, or None.

    Items from the same day, or within 12 hours, are close enough by themselves. Up to 3 days away, the
    items before and after must agree on the place: then you probably stayed there in between.
    """
    i = bisect.bisect(times, taken)
    around = [known[j] for j in (i - 1, i) if 0 <= j < len(known)]
    gap = lambda k: abs(k["taken"] - taken)
    near = [k for k in around if k["taken"] // DAY == taken // DAY or gap(k) <= DAY / 2]
    if not near and len(around) == 2 and max(map(gap, around)) <= 3 * DAY and _km(*around) <= 30:
        near = around
    return min(near, key=gap, default=None)


def update(con, gaz=None):
    """Guess missing locations from items taken around the same time, then name places."""
    known = con.execute(f"""SELECT id, taken, lat, lon FROM media
        WHERE loc_src IN ('gps','manual') AND taken IS NOT NULL AND {dates.TRUSTED} AND missing=0 ORDER BY taken""").fetchall()
    times = [k["taken"] for k in known]
    changed = set()
    # A file-modified date says nothing about when the shutter fired, so skip those. Skip memes too.
    for m in con.execute("""SELECT id, taken, taken_src, loc_src, loc_from, lat, lon, loc_rejected, screenshot, unreal, real_ok, match, loc_conf FROM media
                            WHERE loc_src IS NULL OR loc_src='guess'""").fetchall():
        best = None
        if m["taken"] and m["taken_src"] not in dates.WEAK and not m["loc_rejected"] and (m["real_ok"] or not (m["screenshot"] or m["unreal"])):
            best = closest(m["taken"], known, times)
        if best:
            gap = abs(best["taken"] - m["taken"]) / 3600
            i = bisect.bisect(times, m["taken"])
            both = [k for k in known[max(0, i - 1):i + 1] if abs(k["taken"] - m["taken"]) <= DAY / 2]
            conf = match.place(m["match"], gap, len(both) < 2 or _km(*both) <= 30)
            if conf < match.ENOUGH:
                best = None
        if best and (m["loc_from"], m["lat"], m["lon"], m["loc_conf"]) != (best["id"], best["lat"], best["lon"], conf):
            con.execute("UPDATE media SET lat=?, lon=?, loc_src='guess', loc_from=?, loc_gap=?, loc_conf=?, place=NULL WHERE id=?",
                        (best["lat"], best["lon"], best["id"], gap, conf, m["id"]))
            changed.add(m["id"])
        elif not best and m["loc_src"]:
            con.execute("UPDATE media SET lat=NULL, lon=NULL, loc_src=NULL, loc_from=NULL, loc_gap=NULL, place=NULL WHERE id=?", (m["id"],))
            changed.add(m["id"])
    if db.get_state(con, "places_version") != VERSION:
        con.execute("UPDATE media SET place=NULL WHERE lat IS NOT NULL")
        db.set_state(con, "places_version", VERSION)
    con.commit()
    todo = con.execute("SELECT id, lat, lon FROM media WHERE lat IS NOT NULL AND place IS NULL").fetchall()
    for i in range(0, len(todo), 500):  # short writes, so that the app can save things in between
        named = [((gaz or gazetteer()).name(m["lat"], m["lon"]) or "", m["id"]) for m in todo[i:i + 500]]
        con.executemany("UPDATE media SET place=? WHERE id=?", named)
        for _, mid in named:
            db.refresh_words(con, mid)
            changed.discard(mid)
        con.commit()
    for i in changed:
        db.refresh_words(con, i)
    con.commit()
    return len(changed) + len(todo)
