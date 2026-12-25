"""How likely it is that photos with the same date really belong together.

Phones set their clocks by themselves, but a camera's clock can be wrong. So a camera without GPS has to show that
it was there: on the days when its clock was right, its photos look like the phone photos from that day more than
like the ones from other days, and often show the same people. media.match holds the result, from 0 to 1. It's empty
for photos with a date that doesn't need checking.
"""
import re
from collections import defaultdict

import numpy as np

from . import clocks, dates, db

DAY = 86400
ENOUGH = 0.5  # below this, a photo doesn't get a place, trip, or event from other photos
OK = f"(m.match IS NULL OR m.match>={ENOUGH})"
PRIOR = 0.4
SHOTS, DAYS = 12, 400  # photos per day and days to compare with
PHONE = re.compile(r"iphone|ipad|pixel|\bsm-|galaxy|oneplus|xiaomi|redmi|huawei|motorola|moto ", re.I)


def _logit(p):
    return float(np.log(p / (1 - p)))


def _spread(ids, n=SHOTS):
    return [ids[i] for i in np.unique(np.linspace(0, len(ids) - 1, min(n, len(ids))).astype(int))]


def update(con):
    rows = con.execute(f"""SELECT m.id, m.taken, m.taken_src, m.camera, m.clock, m.loc_src, m.match, {clocks.KEY} AS k FROM media m
        WHERE missing=0 AND scrub=1 AND taken IS NOT NULL AND {dates.TRUSTED} AND screenshot=0 AND NOT {db.UNREAL} ORDER BY taken""").fetchall()
    sure = {r["k"] for r in rows if r["loc_src"] == "gps"}  # GPS sets the clock too
    corrected = {r["id"] for r in rows if r["clock"] is not None and r["taken"] != r["clock"]}
    good, doubtful = [], defaultdict(list)
    for r in rows:
        if (r["k"] is None or r["k"] in sure or PHONE.search(r["camera"] or "") or r["id"] in corrected
                or r["taken_src"] in ("manual", "name", "sidecar")):
            good.append(r)
        else:
            doubtful[(r["k"], int(r["taken"] // DAY))].append(r)
    new = {}
    if doubtful:
        for key, p in _judge(con, good, doubtful).items():
            for r in doubtful[key]:
                new[r["id"]] = round(p, 3)
    old = dict(con.execute("SELECT id, match FROM media WHERE match IS NOT NULL").fetchall())
    out = [(new.get(i), i) for i in {*old, *new} if old.get(i) != new.get(i)]
    for i in range(0, len(out), 500):
        con.executemany("UPDATE media SET match=? WHERE id=?", out[i:i + 500])
        con.commit()
    return len(out)


def _judge(con, good, doubtful):
    """{(camera, day): how likely the date is right}"""
    rng = np.random.default_rng(0)
    times = np.array([g["taken"] for g in good])
    by_day = defaultdict(list)
    for g in good:
        by_day[int(g["taken"] // DAY)].append(g["id"])
    days = sorted(by_day)
    if len(days) > DAYS:
        days = sorted(int(d) for d in rng.choice(days, DAYS, replace=False))
    other = {d: [int(i) for i in rng.permutation(by_day[d])[:SHOTS]] for d in days}

    # The good photos from about the same time as each group
    same, mine = {}, {}
    for key, rs in doubtful.items():
        a, b = min(rs[0]["taken"] - DAY / 2, key[1] * DAY), max(rs[-1]["taken"] + DAY / 2, (key[1] + 1) * DAY)
        lo, hi = np.searchsorted(times, [a, b])
        if hi > lo:
            same[key], mine[key] = [good[i]["id"] for i in range(lo, hi)], _spread([r["id"] for r in rs])
    vec = _vectors(con, {i for x in (other.values(), mine.values(), (_spread(s) for s in same.values())) for ids in x for i in ids})
    who, seen = _people(con, by_day)

    order = [(d, n, i) for d in days for n, i in enumerate(other[d]) if i in vec]
    wall = np.stack([vec[i] for _, _, i in order]) if order else None
    wall_day, wall_n = np.array([o[0] for o in order]), np.array([o[1] for o in order])
    evidence = {}
    for key, near in same.items():
        e = 0.0
        a, b = [vec[i] for i in mine[key] if i in vec], [vec[i] for i in _spread(near) if i in vec]
        if a and b and wall is not None:
            a, b = np.stack(a), np.stack(b)
            here = float((a @ b.T).max(1).mean())
            use = (wall_n < len(b)) & (np.abs(wall_day - key[1]) > 3)  # nearby days can be the same trip
            starts = np.flatnonzero(use & (np.r_[-1, np.where(use, wall_day, -1)[:-1]] != wall_day))
            if len(starts):
                idx = np.flatnonzero(use)
                cut = np.searchsorted(idx, starts)
                sims = a @ wall[idx].T
                there = np.maximum.reduceat(sims, cut, axis=1).mean(0)
                there = there[np.diff(np.r_[cut, len(idx)]) * 2 >= len(b)]  # a day with fewer photos has less chance to match
                if len(there) >= 8:
                    rank = float((there < here).mean())  # with a wrong clock, any rank is equally likely
                    e += float(np.log(np.clip(4 * rank ** 3, .1, 4)))
        us = set().union(*(who.get(r["id"], ()) for r in doubtful[key]))
        them = set().union(*(who.get(i, ()) for i in near))
        if us and them:
            both = us & them  # someone who is in photos every day says little
            e += min(2.0, sum(min(1.6, float(np.log(len(by_day) / seen[p]))) for p in both)) if both else -.35
        evidence[key] = e

    # A clock stays right or wrong for a while, so days around the same time count too.
    out, by_cam = {}, defaultdict(list)
    for k, d in evidence:
        by_cam[k].append(d)
    for key in doubtful:
        ds = np.array(by_cam.get(key[0], []), float)
        w = np.exp(-np.abs(ds - key[1]) / 30)
        total = float(sum(x * evidence[(key[0], int(d))] for x, d in zip(w, ds)))
        out[key] = float(1 / (1 + np.exp(-np.clip(_logit(PRIOR) + total, -4, 4))))
    return out


def _vectors(con, ids):
    ids, out = sorted(ids), {}
    for i in range(0, len(ids), 500):
        part = ids[i:i + 500]
        for r in con.execute(f"SELECT media_id, emb FROM frames WHERE emb IS NOT NULL AND media_id IN ({','.join('?' * len(part))}) ORDER BY id DESC", part):
            out[r["media_id"]] = r["emb"]  # the first frame wins
    if not out:
        return {}
    sizes = [len(e) for e in out.values()]
    size = max(set(sizes), key=sizes.count)  # the search model can change halfway
    vs = {k: np.frombuffer(e, np.float16).astype(np.float32) for k, e in out.items() if len(e) == size}
    return {k: v / (np.linalg.norm(v) or 1) for k, v in vs.items()}


def _people(con, by_day):
    who = defaultdict(set)
    for r in con.execute("SELECT f.media_id, f.person_id FROM facelist f JOIN people p ON p.id=f.person_id WHERE p.hidden=0"):
        who[r["media_id"]].add(r["person_id"])
    seen = defaultdict(int)
    for ids in by_day.values():
        for p in set().union(*(who.get(i, ()) for i in ids)):
            seen[p] += 1
    return who, seen


def place(match, gap_hours, agree=True):
    """How likely a borrowed location is right: the date has to be right, and nobody moved in between."""
    stay = 1 - .15 * min(1, gap_hours / 12) if gap_hours <= 24 else .7
    return round((.97 if match is None else match) * stay * (1 if agree else .8), 3)
