"""Corrects photos from a camera whose clock was set wrong.

media.clock keeps what the camera wrote, so a correction can be changed or removed at any time.
Files are never changed.
"""
from . import dates

# Files without a camera name are grouped by kind and size, whichever way up they are.
KEY = "COALESCE(camera, '|' || kind || '|' || MAX(width, height) || ' × ' || MIN(width, height))"


def label(key):
    if key.startswith("|"):
        _, kind, size = key.split("|")
        return f"Unnamed camera, {size} {kind}s"
    return key


def apply(con):
    """Set each date from the camera's own date and the newest correction that covers it."""
    con.execute("UPDATE media SET clock=taken WHERE clock IS NULL AND taken_src='camera'")
    rules = {}
    for r in con.execute("SELECT * FROM clock_fixes ORDER BY id DESC"):
        rules.setdefault(r["camera"], []).append(r)
    out = []
    for m in con.execute(f"SELECT id, clock, taken, taken_src, file_date, {KEY} AS k FROM media WHERE clock IS NOT NULL AND taken_src!='manual'"):
        r = next((r for r in rules.get(m["k"], []) if (r["lo"] is None or m["clock"] >= r["lo"]) and (r["hi"] is None or m["clock"] < r["hi"])), None)
        if r:
            new = m["clock"] + r["shift"], "camera"
        elif dates.sane(m["clock"]) is not None and m["clock"] >= dates.OLDEST_CAMERA:
            new = m["clock"], "camera"
        elif m["taken_src"] == "camera":  # its correction was removed, and the camera's date is impossible
            new = m["file_date"], "mtime"
        else:
            continue
        if new != (m["taken"], m["taken_src"]):
            out.append((*new, m["id"]))
    for i in range(0, len(out), 500):  # short writes, so that the app can save things in between
        con.executemany("UPDATE media SET taken=?, taken_src=? WHERE id=?", out[i:i + 500])
        con.commit()
    con.commit()
    return len(out)


def cameras(con):
    fixes = {}
    for r in con.execute("SELECT * FROM clock_fixes ORDER BY id"):
        fixes.setdefault(r["camera"], []).append(dict(r))
    rows = con.execute(f"""SELECT {KEY} AS key, camera, COUNT(*) AS count, COUNT(match) AS judged, SUM(match<0.25) AS doubted, MIN(clock) AS first, MAX(clock) AS last FROM media
                           WHERE clock IS NOT NULL AND missing=0 GROUP BY 1 ORDER BY camera IS NULL, count DESC""").fetchall()
    return [{**dict(r), "name": label(r["key"]), "suspect": r["judged"] >= 10 and r["doubted"] >= .3 * r["judged"], "fixes": fixes.get(r["key"], [])}
            for r in rows if r["camera"] or r["count"] >= 5 or r["key"] in fixes]


def shots(con, key):
    """Every picture from one camera, by the date that the camera wrote."""
    return [list(r) for r in con.execute(f"SELECT id, clock FROM media WHERE clock IS NOT NULL AND missing=0 AND {KEY}=? ORDER BY clock, id", (key,))]


def of_item(con, mid):
    r = con.execute(f"SELECT {KEY} AS key, clock FROM media WHERE id=? AND clock IS NOT NULL", (mid,)).fetchone()
    return {"key": r["key"], "name": label(r["key"]), "clock": r["clock"]} if r else None
