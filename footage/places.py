"""Offline place names, and guessed locations for cameras without GPS."""
import bisect
import io
import zipfile

import httpx
import numpy as np

from . import config, db

BASE = "https://download.geonames.org/export/dump/"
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


def update(con, gaz=None):
    """Guess missing locations from the closest same-day item that has one, then name places."""
    known = con.execute("""SELECT id, taken, lat, lon FROM media
        WHERE loc_src IN ('gps','manual') AND taken IS NOT NULL AND taken_src!='mtime' AND missing=0 ORDER BY taken""").fetchall()
    times = [k["taken"] for k in known]
    changed = set()
    # A file-modified date says nothing about when the shutter fired, so skip those.
    for m in con.execute("""SELECT id, taken, taken_src, loc_src, loc_from, lat, lon, loc_rejected, screenshot FROM media
                            WHERE loc_src IS NULL OR loc_src='guess'""").fetchall():
        best = None
        if m["taken"] and m["taken_src"] != "mtime" and not m["loc_rejected"] and not m["screenshot"]:
            i = bisect.bisect(times, m["taken"])
            near = [known[j] for j in (i - 1, i) if 0 <= j < len(known) and times[j] // 86400 == m["taken"] // 86400]
            best = min(near, key=lambda k: abs(k["taken"] - m["taken"]), default=None)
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
