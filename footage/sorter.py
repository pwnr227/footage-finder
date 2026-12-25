"""Sorts the library by itself: landscapes, vacations, and boring everyday pictures.

Nothing on disk moves. Topics come from the vectors that search already uses, so sorting doesn't analyze files again.
"""
from collections import Counter, defaultdict

import numpy as np

from . import clocks, dates, db, match

DAY = 86400
LANDSCAPE = ["a landscape photo", "a photo of mountains", "a photo of a beach and the ocean", "a photo of a sunset", "a photo of a forest",
             "a photo of a lake", "a photo of a waterfall", "a photo of a desert", "a scenic view of nature", "a photo of the countryside"]
ANIMALS = ["a photo of a dog", "a photo of a cat", "a photo of a pet", "a photo of a bird", "a photo of a wild animal", "a photo of a horse",
           "a photo of a fish or sea animal", "a photo of farm animals"]
FOOD = ["a photo of a meal on a plate", "a photo of a home-cooked meal", "a photo of a dish at a restaurant", "a photo of a dessert",
        "a photo of a pizza", "a photo of a drink"]
EVENTS = {
    "birthday": ["a photo of a birthday party", "a photo of a birthday cake with candles", "a photo of someone blowing out candles"],
    "wedding": ["a photo of a wedding", "a photo of a bride and groom", "a photo of a wedding reception"],
    "holiday": ["a photo of a Christmas celebration", "a photo of a decorated Christmas tree", "a photo of children in Halloween costumes",
                "a photo of a Thanksgiving dinner", "a photo of fireworks"],
    "concert": ["a photo of a concert", "a photo of a band on a stage", "a photo of a crowd at a music festival"],
    "graduation": ["a photo of a graduation ceremony", "a photo of a person in a graduation gown"],
}
BORING = {
    "groceries": ["a photo of groceries", "a photo of supermarket shelves", "a photo of a shopping cart in a store",
                  "a photo of packaged food products in a store"],
    "menus": ["a photo of a restaurant menu", "a photo of a lunch menu", "a photo of a menu board with prices"],
    "screens": ["a photo of a computer screen", "a photo of a laptop on a desk", "a photo of a monitor showing text", "a photo of an office desk"],
    "receipts": ["a photo of a receipt", "a photo of a bill"],
    "documents": ["a photo of a printed document", "a photo of a form", "a photo of a letter", "a photo of a page of text"],
    "notes and whiteboards": ["a photo of handwritten notes", "a photo of a whiteboard with writing"],
    "labels": ["a photo of a product label", "a photo of a barcode", "a photo of a serial number", "a photo of a nutrition facts label",
               "a photo of a medicine box"],
    "parking": ["a photo of a parking garage", "a photo of a parking sign"],
}
DOCUMENTS = ("receipts", "documents", "notes and whiteboards", "labels", "menus")
OTHER = ["a photo of a person", "a photo of friends or family", "a photo of children playing", "a photo of a baby",
         "a photo of people at a restaurant", "a photo of a living room", "a photo of a city street", "a photo of a historic building",
         "a photo of a museum", "a photo of a car", "a photo of a sports game", "a photo of flowers", "a photo of artwork",
         "a photo of an outdoor market", "a photo of people working", "a selfie", "a photo of a church interior", "a photo of a toy"]
# How far ahead a topic must be. Measured on labeled photos; Boring and events are stricter, because mistakes cost more.
MARGIN = {"landscape": 0.005, "animals": 0.0, "food": 0.005, "event": 0.015, "boring": 0.015}

TRIP_KM, TRIP_GAP, TRIP_DAYS, TRIP_ITEMS = 80, 4 * DAY, 2, 5
PLACE_KM = 0.5  # phones drift, and offices and campuses are large


class Topics:
    def __init__(self, texts):
        self.groups = {k: texts(v) for k, v in {"landscape": LANDSCAPE, "animals": ANIMALS, "food": FOOD, **EVENTS, **BORING}.items()}
        self.other = texts(OTHER)

    def scores(self, vec):
        s = {k: float((v @ vec).max()) for k, v in self.groups.items()}
        best = max(s, key=s.get)
        return best, s[best] - float((self.other @ vec).max())

    def label(self, vec):
        best, lead = self.scores(vec)
        kind = "event" if best in EVENTS else "boring" if best in BORING else best
        return best if lead > MARGIN[kind] else ""


def pending(con):
    return con.execute("SELECT COUNT(*) FROM media WHERE topic IS NULL AND meaning=1 AND missing=0 AND kind='photo'").fetchone()[0]


def label_topics(con, get_topics):
    ids = [r[0] for r in con.execute("SELECT id FROM media WHERE topic IS NULL AND meaning=1 AND missing=0 AND kind='photo'")]
    topics = get_topics() if ids else None
    for i in range(0, len(ids), 500):
        out = []
        for mid in ids[i:i + 500]:
            r = con.execute("SELECT emb FROM frames WHERE media_id=? AND emb IS NOT NULL", (mid,)).fetchone()
            out.append((topics.label(np.frombuffer(r[0], np.float16).astype(np.float32)) if r else "", mid))
        con.executemany("UPDATE media SET topic=? WHERE id=?", out)
        con.commit()
    return len(ids)


# --- Places -------------------------------------------------------------------

def km(lat, lon, lats, lons):
    la, lb = np.radians(lat), np.radians(lats)
    h = np.sin((lb - la) / 2) ** 2 + np.cos(la) * np.cos(lb) * np.sin(np.radians(np.asarray(lons) - lon) / 2) ** 2
    return 12742 * np.arcsin(np.sqrt(np.minimum(1, h)))


def frequent_places(con, limit=20):
    """Spots with the most photos, so that home and work can be marked without a street map."""
    rows = con.execute("""SELECT id, lat, lon, taken, place FROM media WHERE missing=0 AND loc_src IN ('gps','manual')
                          AND taken IS NOT NULL""").fetchall()
    if not rows:
        return []
    lat, lon, t = (np.array([r[k] for r in rows], float) for k in ("lat", "lon", "taken"))
    cells = Counter(zip(np.round(lat / .003).astype(int).tolist(), np.round(lon / .004).astype(int).tolist()))
    free, out = np.ones(len(rows), bool), []
    for (a, b), n in cells.most_common(400):
        near = free & (km(a * .003, b * .004, lat, lon) < PLACE_KM)
        if near.sum() < 5:
            continue
        idx = np.flatnonzero(near)
        c = (float(np.median(lat[idx])), float(np.median(lon[idx])))
        idx = np.flatnonzero(free & (km(*c, lat, lon) < PLACE_KM))
        if len(idx) < 5:
            continue
        free[idx] = False
        day, hour = t[idx] // DAY, t[idx] % DAY / 3600
        work = float(np.mean(((day + 3) % 7 < 5) & (hour >= 8) & (hour < 18)))
        pick = [rows[i]["id"] for i in idx[np.linspace(0, len(idx) - 1, min(4, len(idx))).astype(int)]]
        out.append({"lat": c[0], "lon": c[1], "items": len(idx), "days": len(set(day.tolist())), "place": rows[idx[0]]["place"],
                    "workday": work > .8, "samples": pick})
    return sorted(out, key=lambda p: -p["days"])[:limit]


def marked(con, kind):
    return [dict(r) for r in con.execute("SELECT id, name, lat, lon FROM spots WHERE kind=?", (kind,))]


# --- Boring ---------------------------------------------------------------------

def update_boring(con):
    """Everyday pictures without people, plus most pictures from places that you marked."""
    con.execute("UPDATE media SET boring=NULL WHERE boring IS NOT NULL")
    con.execute(f"""UPDATE media SET boring=topic WHERE topic IN ({','.join('?' * len(BORING))}) AND NOT EXISTS
        (SELECT 1 FROM facelist f JOIN people p ON p.id=f.person_id WHERE f.media_id=media.id AND p.hidden=0)""", list(BORING))
    spots = marked(con, "boring")
    if spots:
        rows = con.execute("""SELECT id, lat, lon FROM media WHERE missing=0 AND lat IS NOT NULL
            AND (loc_src IN ('gps','manual') OR loc_gap<=1) AND COALESCE(topic,'')!='landscape' AND NOT EXISTS
            (SELECT 1 FROM facelist f JOIN people p ON p.id=f.person_id WHERE f.media_id=media.id AND p.hidden=0 AND p.name IS NOT NULL)""").fetchall()
        if rows:
            lat, lon = np.array([r["lat"] for r in rows]), np.array([r["lon"] for r in rows])
            for s in spots:
                hit = np.flatnonzero(km(s["lat"], s["lon"], lat, lon) < PLACE_KM)
                con.executemany("UPDATE media SET boring=? WHERE id=?", [("at " + s["name"], rows[i]["id"]) for i in hit])


# --- Vacations --------------------------------------------------------------------

def _homes(con, rows):
    """A function that gives the home locations for a year. Homes that the user marked win."""
    mine = [(s["lat"], s["lon"]) for s in marked(con, "home")]
    if mine:
        return lambda year: mine
    by_year = defaultdict(lambda: defaultdict(set))
    for r in rows:
        cell = (round(r["lat"] / .2), round(r["lon"] / .25))
        for key in (int(r["taken"] // (DAY * 365.2425)), None):
            by_year[key][cell].add(r["taken"] // DAY)

    def best(key):
        c, days = max(by_year[key].items(), key=lambda x: len(x[1]), default=(None, ()))
        return ((c[0] * .2, c[1] * .25), len(days)) if c else (None, 0)

    cache = {}

    def home(year):
        if year not in cache:
            here, days = best(year)
            cache[year] = [here] if days >= 15 else [best(None)[0]]
        return cache[year]
    return home


def split(place):
    """'Lagos, Faro, Portugal' -> (city, region, country)"""
    p = (place or "").split(", ")
    return (p[0], p[1] if len(p) > 2 else p[0], p[-1]) if p[0] else ("", "", "")


def find_trips(rows, home_for, rules=()):
    """rows: located items in time order. Returns [{start, end, ids}]."""
    trips, cur = [], []

    def close():
        if len(cur) >= TRIP_ITEMS and len({r["taken"] // DAY for r in cur}) >= TRIP_DAYS:
            trips.append({"start": cur[0]["taken"], "end": cur[-1]["taken"], "rows": list(cur)})
        cur.clear()

    for r in rows:
        homes = home_for(int(r["taken"] // (DAY * 365.2425)))
        away = min(float(km(h[0], h[1], r["lat"], r["lon"])) for h in homes) > TRIP_KM
        if not away or (cur and r["taken"] - cur[-1]["taken"] > TRIP_GAP):
            close()
        if away:
            cur.append(r)
    close()
    return trips


def _overlaps(a, b):
    both = min(a["end"], b["end"]) - max(a["start"], b["start"])
    return both > 0.5 * max(1, min(a["end"] - a["start"], b["end"] - b["start"]))


def update_trips(con):
    rows = con.execute(f"""SELECT m.id, m.taken, m.lat, m.lon, m.place FROM media m WHERE missing=0 AND lat IS NOT NULL
        AND taken IS NOT NULL AND {dates.TRUSTED} AND NOT {db.UNREAL} ORDER BY taken""").fetchall()
    con.execute("UPDATE media SET trip=NULL WHERE trip IS NOT NULL")
    con.execute("DELETE FROM trips")
    if not rows:
        return
    home_for = _homes(con, rows)
    near = Counter()
    for r in rows:
        h = home_for(int(r["taken"] // (DAY * 365.2425)))
        if min(float(km(x[0], x[1], r["lat"], r["lon"])) for x in h) <= TRIP_KM:
            near[r["place"]] += 1
    base = near.most_common(1)[0][0] if near else None
    db.set_state(con, "home_guess", base)
    country = split(base)[2]
    rules = [dict(r) for r in con.execute("SELECT * FROM trip_rules")]
    for t in find_trips(rows, home_for):
        rule = next((r for r in rules if _overlaps(t, r)), {})
        if rule.get("dismissed"):
            continue
        parts = [split(r["place"]) for r in t["rows"] if r["place"]]
        areas = Counter((c if c != country else reg) for _, reg, c in parts)
        top = [a for a, n in areas.most_common(3) if n >= .15 * len(parts)] or ["Somewhere new"]
        cities = Counter(p[0] for p in parts).most_common(1)
        title = f"{cities[0][0]}, {top[0]}" if len(top) == 1 and cities and cities[0][1] >= .6 * len(parts) and cities[0][0] != top[0] else " and ".join(
            [", ".join(top[:-1]), top[-1]] if len(top) > 1 else top)
        tid = int(t["start"])
        con.execute("INSERT OR REPLACE INTO trips(id, start, end, title, area) VALUES(?,?,?,?,?)",
                    (tid, t["start"], t["end"], rule.get("name") or title, top[0]))
        con.executemany("UPDATE media SET trip=? WHERE id=?", [(tid, r["id"]) for r in t["rows"]])
        # Pictures without a location, taken in the middle of a trip, belong to it too.
        con.execute(f"""UPDATE media SET trip=? WHERE id IN (SELECT m.id FROM media m WHERE lat IS NULL AND missing=0 AND {dates.TRUSTED}
                        AND taken BETWEEN ? AND ? AND NOT {db.UNREAL} AND loc_rejected=0 AND {match.OK})""", (tid, t["start"], t["end"]))


# --- Events -------------------------------------------------------------------------

def find_events(rows, gap=6 * 3600, least=4):
    """rows: event-like photos in time order, as (id, taken, topic). An event needs a few photos of the same kind close together."""
    out = []
    for kind in EVENTS:
        cur = []
        for r in [r for r in rows if r["topic"] == kind] + [None]:
            if cur and (r is None or r["taken"] - cur[-1]["taken"] > gap):
                if len(cur) >= least:
                    out.append({"kind": kind, "start": cur[0]["taken"], "end": cur[-1]["taken"], "n": len(cur)})
                cur = []
            if r is not None:
                cur.append(r)
    # Keep the stronger of two kinds at the same time, such as a birthday with a band.
    out.sort(key=lambda e: -e["n"])
    keep = []
    for e in out:
        if all(e["end"] + 3600 < k["start"] or e["start"] - 3600 > k["end"] for k in keep):
            keep.append(e)
    return sorted(keep, key=lambda e: e["start"])


def update_events(con):
    con.execute("UPDATE media SET event=NULL WHERE event IS NOT NULL")
    names = {r["id"]: r for r in con.execute("SELECT * FROM events WHERE name IS NOT NULL OR dismissed=1")}
    con.execute("DELETE FROM events WHERE name IS NULL AND dismissed=0")
    rows = con.execute(f"""SELECT m.id, m.taken, m.topic, CASE WHEN {match.OK} THEN NULL ELSE {clocks.KEY} END AS alone FROM media m
        WHERE missing=0 AND kind='photo' AND taken IS NOT NULL AND {dates.TRUSTED}
        AND topic IN ({','.join('?' * len(EVENTS))}) AND NOT {db.UNREAL} ORDER BY taken""", list(EVENTS)).fetchall()
    # A camera that probably has the wrong date gets its own events instead of joining the others.
    used = set()
    for cam in sorted({r["alone"] for r in rows}, key=lambda c: c or ""):
        mine, args = (match.OK, ()) if cam is None else (f"NOT {match.OK} AND {clocks.KEY}=?", (cam,))
        for e in find_events([r for r in rows if r["alone"] == cam]):
            old = next((n for n in names.values() if n["kind"] == e["kind"] and _overlaps(e, n) and n["id"] not in used), None)
            eid = old["id"] if old else int(e["start"])
            while eid in used:
                eid += 1
            used.add(eid)
            con.execute("INSERT OR REPLACE INTO events(id, start, end, kind, name, dismissed) VALUES(?,?,?,?,?,?)",
                        (eid, e["start"], e["end"], e["kind"], old["name"] if old else None, old["dismissed"] if old else 0))
            # Everything taken around then belongs to the event, not only the cake.
            con.execute(f"""UPDATE media SET event=? WHERE id IN (SELECT m.id FROM media m WHERE missing=0 AND {dates.TRUSTED}
                            AND taken BETWEEN ? AND ? AND NOT {db.UNREAL} AND NOT {db.BORING} AND {mine})""",
                        (eid, e["start"] - 1800, e["end"] + 1800, *args))


# --- Highlights ---------------------------------------------------------------------

def highlights(con, ids, count=12):
    """A short, varied set: good photos first, but never two that look alike, and spread over the whole trip."""
    if len(ids) < 8:
        return []
    marks = ",".join("?" * len(ids))
    rows = con.execute(f"""SELECT m.id, m.taken, m.favorite, m.sharp, m.bright, m.topic, f.emb,
        (SELECT COUNT(DISTINCT x.person_id) FROM facelist x JOIN people p ON p.id=x.person_id WHERE x.media_id=m.id AND p.hidden=0 AND p.name IS NOT NULL) AS known
        FROM media m JOIN frames f ON f.media_id=m.id WHERE m.id IN ({marks}) AND m.kind='photo' AND f.emb IS NOT NULL ORDER BY m.taken""", ids).fetchall()
    if not rows:
        return []
    vecs = np.stack([np.frombuffer(r["emb"], np.float16) for r in rows]).astype(np.float32)
    sharp = np.log1p(np.array([r["sharp"] or 0 for r in rows]))
    sharp = sharp / (sharp.max() or 1)
    base = np.array([2.0 * r["favorite"] + .5 * min(2, r["known"]) + .4 * (r["topic"] == "landscape") - .8 * ((r["bright"] or 90) < 35)
                     for r in rows]) + sharp
    part = np.minimum(np.arange(len(rows)) * 6 // len(rows), 5)
    used, chosen = Counter(), []
    alike = np.zeros(len(rows))
    while len(chosen) < min(count, max(4, len(rows) // 4)):
        score = base - 6 * np.maximum(0, alike - .72) - .5 * np.array([used[p] for p in part])
        score[alike > .92] = -np.inf
        i = int(score.argmax())
        if not np.isfinite(score[i]):
            break
        chosen.append(i)
        used[part[i]] += 1
        alike = np.maximum(alike, vecs @ vecs[i])
        alike[i] = 1
    return [rows[i]["id"] for i in sorted(chosen)]


def update(con):
    update_boring(con)
    update_trips(con)
    update_events(con)
    con.commit()


def trip_sections(rows):
    """Split a trip's items by town, in the order of the visit. Stray items go under their region."""
    n = Counter(split(r["place"])[0] for r in rows if r["place"])
    out = {}
    for r in rows:
        city, region, _ = split(r["place"])
        key = "Place unknown" if not city else city if n[city] >= 3 or city == region else f"Elsewhere in {region}"
        out.setdefault(key, []).append(r["id"])
    if "Place unknown" in out:
        out["Place unknown"] = out.pop("Place unknown")
    return out
