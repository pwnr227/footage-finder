"""Offline place names, and guessed locations for cameras without GPS."""
import bisect
import io
import zipfile

import httpx
import numpy as np

from . import config, db

BASE = "https://download.geonames.org/export/dump/"
DAY = 86400
FILES = ("cities15000.zip", "admin1CodesASCII.txt", "countryInfo.txt")


class Gazetteer:
    def __init__(self):
        d = config.HOME / "places"
        d.mkdir(parents=True, exist_ok=True)
        for f in FILES:
            config.fetch(BASE + f, d / f)
        admin = dict(l.split("\t")[:2] for l in (d / FILES[1]).read_text("utf8").splitlines())
        country = {p[0]: p[4] for l in (d / FILES[2]).read_text("utf8").splitlines()
                   if not l.startswith("#") and len(p := l.split("\t")) > 4}
        pts, self.names = [], []
        text = zipfile.ZipFile(io.BytesIO((d / FILES[0]).read_bytes())).read("cities15000.txt").decode("utf8")
        for l in text.splitlines():
            p = l.split("\t")
            pts.append((float(p[4]), float(p[5])))
            parts = [p[1], admin.get(f"{p[8]}.{p[10]}"), country.get(p[8])]
            self.names.append(", ".join(dict.fromkeys(x for x in parts if x)))
        self.xyz = self._xyz(np.array(pts))

    @staticmethod
    def _xyz(p):
        la, lo = np.radians(p[..., 0]), np.radians(p[..., 1])
        return np.stack([np.cos(la) * np.cos(lo), np.cos(la) * np.sin(lo), np.sin(la)], -1)

    def name(self, lat, lon):
        d = self.xyz @ self._xyz(np.array([lat, lon]))
        i = int(d.argmax())
        km = 6371 * float(np.arccos(min(1.0, d[i])))
        return self.names[i] if km < 150 else None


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
    known = con.execute("""SELECT id, taken, lat, lon FROM media
        WHERE loc_src IN ('gps','manual') AND taken IS NOT NULL AND taken_src!='mtime' AND missing=0 ORDER BY taken""").fetchall()
    times = [k["taken"] for k in known]
    changed = set()
    # A file-modified date says nothing about when the shutter fired, so skip those. Skip memes too.
    for m in con.execute("""SELECT id, taken, taken_src, loc_src, loc_from, lat, lon, loc_rejected, screenshot, unreal, real_ok FROM media
                            WHERE loc_src IS NULL OR loc_src='guess'""").fetchall():
        best = None
        if m["taken"] and m["taken_src"] != "mtime" and not m["loc_rejected"] and (m["real_ok"] or not (m["screenshot"] or m["unreal"])):
            best = closest(m["taken"], known, times)
        if best and (m["loc_from"], m["lat"], m["lon"]) != (best["id"], best["lat"], best["lon"]):
            con.execute("UPDATE media SET lat=?, lon=?, loc_src='guess', loc_from=?, loc_gap=?, place=NULL WHERE id=?",
                        (best["lat"], best["lon"], best["id"], abs(best["taken"] - m["taken"]) / 3600, m["id"]))
            changed.add(m["id"])
        elif not best and m["loc_src"]:
            con.execute("UPDATE media SET lat=NULL, lon=NULL, loc_src=NULL, loc_from=NULL, loc_gap=NULL, place=NULL WHERE id=?", (m["id"],))
            changed.add(m["id"])
    todo = con.execute("SELECT id, lat, lon FROM media WHERE lat IS NOT NULL AND place IS NULL").fetchall()
    if todo:
        try:
            gaz = gaz or Gazetteer()
            for m in todo:
                con.execute("UPDATE media SET place=? WHERE id=?", (gaz.name(m["lat"], m["lon"]) or "", m["id"]))
                changed.add(m["id"])
        except httpx.HTTPError as e:
            print(f"Place names are unavailable ({e}). They'll be added on the next run.")
    for i in changed:
        db.refresh_words(con, i)
    con.commit()
    return len(changed)
