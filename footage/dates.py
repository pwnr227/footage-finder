"""Works out when a picture was taken if its camera data doesn't say.

A wrong date is worse than none: a file's own date is often just the day it was downloaded, so it's
used only when it doesn't look like part of a bulk download.
"""
import json
import os
import re
from bisect import bisect_left
from collections import Counter, defaultdict
from datetime import datetime, timezone

from . import db

DAY = 86400
VERSION = 1
OLDEST_CAMERA = datetime(1990, 1, 1, tzinfo=timezone.utc).timestamp()
WEAK = ("mtime", "estimate", "unknown")  # not good enough for finding trips, events, or locations
TRUSTED = "COALESCE(taken_src,'unknown') NOT IN ('mtime','estimate','unknown')"
BULK = 15  # this many undated files from the same day means a download or a copy


def wall(dt):
    return dt.replace(tzinfo=timezone.utc).timestamp()


def sane(ts):
    return ts if ts is not None and wall(datetime(1900, 1, 1)) < ts < wall(datetime.now()) + 2 * DAY else None


def parse(text):
    """Read dates such as 2021:05:06 07:08:09 or 2021-05-06T07:08:09+02:00 as local time."""
    m = re.match(r"\s*(\d{4})[:-](\d\d)[:-](\d\d)(?:[T ](\d\d):(\d\d)(?::(\d\d))?)?", str(text or ""))
    if m:
        try:
            return sane(wall(datetime(*(int(x) if x else 0 for x in m.groups()))))
        except ValueError:
            pass


def from_name(name):
    """A date in the file name. Without a time, it counts as noon."""
    m = re.search(r"(?<!\d)((?:19|20)\d\d)([-_.]?)([01]\d)\2([0-3]\d)(?!\d)(?:[-_. T]+(?:at )?([0-2]\d)[-_.:]?([0-5]\d)[-_.:]?([0-5]\d)(?!\d))?", name)
    if m:
        y, _, mo, d, h, mi, s = m.groups()
        try:
            return sane(wall(datetime(int(y), int(mo), int(d), *((int(h), int(mi), int(s)) if h else (12, 0, 0)))))
        except ValueError:
            pass


def embedded(info, exif):
    """Dates outside the usual camera field: XMP, PNG text, and the general EXIF date."""
    for k in ("xmp", "XML:com.adobe.xmp"):
        x = info.get(k)
        if x:
            x = x.decode("utf8", "replace") if isinstance(x, bytes) else str(x)
            for tag in ("DateTimeOriginal", "photoshop:DateCreated", "xmp:CreateDate"):
                m = re.search(tag + r"(?:=\"|>)([^\"<]+)", x)
                if m and (t := parse(m[1])):
                    return t
    return parse(info.get("Creation Time")) or parse(info.get("date:create")) or parse(exif.get(0x0132))


def sidecar(path):
    """Google Photos exports keep the date in a .json file next to the picture."""
    folder, name = os.path.split(path)
    for n in (name + ".json", name + ".supplemental-metadata.json", os.path.splitext(name)[0] + ".json"):
        try:
            with open(os.path.join(folder, n), encoding="utf8") as f:
                t = int(json.load(f)["photoTakenTime"]["timestamp"])
            return sane(wall(datetime.fromtimestamp(t)))
        except (OSError, ValueError, KeyError, TypeError):
            continue


def of_file(st):
    """The older of the created and modified dates. Copying usually resets only one of them."""
    born = getattr(st, "st_birthtime", None) or (st.st_ctime if os.name == "nt" else st.st_mtime)
    return min(st.st_mtime, born)


def _stem(name):
    """'IMG_E1234 (1).HEIC' -> 'img_1234', so that edits and Live Photo videos match their original."""
    s = os.path.splitext(name)[0].lower()
    s = re.sub(r"(?:\s*\(\d+\)|\s*-?\s*copy|[-_ ]edited)+$", "", s)
    return re.sub(r"^img_e(\d+)$", r"img_\1", s)


def update(con):
    """Settle the files whose own data has no date. Uses only the index, so it's quick to repeat."""
    from . import clocks
    clocks.apply(con)
    rows = con.execute("SELECT id, folder, name, taken, taken_src, file_date FROM media WHERE missing=0 AND scrub=1").fetchall()
    known, series = {}, defaultdict(list)
    open_ = []
    for r in rows:
        weak = r["taken_src"] in (*WEAK, "pair", "sequence", None)
        if weak:
            open_.append(r)
        else:
            known.setdefault((r["folder"], _stem(r["name"])), r["taken"])
            m = re.fullmatch(r"([a-z_ -]*?)(\d{4,5})", _stem(r["name"]))
            if m and r["taken_src"] in ("camera", "manual"):
                series[(r["folder"], m[1])].append((int(m[2]), r["taken"]))
    for v in series.values():
        v.sort()
    per_day = Counter(int(r["file_date"] // DAY) for r in open_ if r["file_date"])
    out = []
    for r in open_:
        taken, src = known.get((r["folder"], _stem(r["name"]))), "pair"
        if taken is None:
            m = re.fullmatch(r"([a-z_ -]*?)(\d{4,5})", _stem(r["name"]))
            s = series.get((r["folder"], m[1]), []) if m else []
            if s:
                n = int(m[2])
                i = bisect_left(s, (n,))
                if 0 < i < len(s):
                    (a, ta), (b, tb) = s[i - 1], s[i]
                    # Numbers start over at 9999, so the neighbors must be close in both number and time.
                    if b - a <= 60 and 0 <= tb - ta <= 14 * DAY:
                        taken, src = ta + (tb - ta) * (n - a) / max(1, b - a), "sequence" if tb - ta <= DAY else "estimate"
        if taken is None:
            bulk = not r["file_date"] or per_day[int(r["file_date"] // DAY)] >= BULK
            taken, src = (None, "unknown") if bulk else (r["file_date"], "mtime")
        if (taken, src) != (r["taken"], r["taken_src"]):
            out.append((taken, src, r["id"]))
    for i in range(0, len(out), 500):
        con.executemany("UPDATE media SET taken=?, taken_src=? WHERE id=?", out[i:i + 500])
        con.commit()
    return len(out)


def reread(con, tz, check=lambda: None):
    """Once per file after an update: look inside files that earlier versions dated by the file itself.
    Files that are only in iCloud wait until they're on this computer."""
    from . import media
    rows = con.execute("""SELECT id, path, kind FROM media WHERE missing=0 AND scrub=1 AND date_version<?
                       AND COALESCE(taken_src,'mtime') NOT IN ('camera','manual')""", (VERSION,)).fetchall()
    if rows:
        print(f"Checking the dates of {len(rows)} files...", flush=True)
    for r in rows:
        check()
        try:
            st = os.stat(r["path"])
            if media.online_only(st):
                con.execute("UPDATE media SET file_date=? WHERE id=?", (wall(datetime.fromtimestamp(of_file(st))), r["id"]))
            else:
                m = media.read_meta(r["path"], r["kind"], tz)
                con.execute("UPDATE media SET taken=?, taken_src=?, file_date=?, clock=?, date_version=? WHERE id=?",
                            (m["taken"], m["taken_src"], m["file_date"], m.get("clock"), VERSION, r["id"]))
        except Exception:  # unreadable now; keep what we have
            continue
        con.commit()
    return len(rows)
