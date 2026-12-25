import numpy as np
import pytest


@pytest.fixture
def con(tmp_path, monkeypatch):
    from footage import config, db
    monkeypatch.setattr(config, "HOME", tmp_path / "home")
    c = db.connect()
    db.set_state(c, "siglip", "fake")
    c.commit()
    return c


def add(con, name, taken=0.0, kind="photo", vec=None, **kw):
    kw = {"taken_src": "camera", **kw}
    cols = ["path", "folder", "name", "kind", "size", "mtime", "taken", "scrub", *kw]
    mid = con.execute(f"INSERT INTO media({','.join(cols)}) VALUES({','.join('?' * len(cols))})",
                      ("/lib/" + name, "/lib", name, kind, 1, 1, taken, 1, *kw.values())).lastrowid
    if vec is not None:
        v = np.array(vec, np.float16)
        con.execute("INSERT INTO frames(media_id, t, file, emb) VALUES(?,?,?,?)", (mid, 0, "x.jpg", v.tobytes()))
    from footage import db
    db.refresh_words(con, mid)
    db.bump(con, "vec_version")
    con.commit()
    return mid


class Gaz:
    def name(self, lat, lon):
        return "Lagos, Faro, Portugal"


def scrub(duration, scene, **kw):
    from footage.media import scrub_times
    look = lambda t, slack: (t, np.full((18, 32), scene(t), np.float32), None)
    return [t for t, _ in scrub_times(duration, look, 1.0, 10.0, kw.pop("max_frames", 400), **kw)]


def test_static_clip_keeps_a_frame_every_ten_seconds():
    assert scrub(60, lambda t: 100) == [0, 11, 21, 31, 41, 51] or np.diff(scrub(60, lambda t: 100)).min() >= 9.9


def test_action_is_sampled_densely():
    assert len(scrub(30, lambda t: (int(t) % 2) * 100)) >= 25


def test_short_shot_in_a_static_clip_is_not_missed():
    assert any(20 <= t < 23 for t in scrub(60, lambda t: 200 if 20 <= t < 23 else 50))


def test_long_video_respects_the_frame_limit():
    ts = scrub(7200, lambda t: (int(t / 7) % 2) * 100, max_frames=50)
    assert len(ts) <= 50 and ts[-1] > 6000


def test_location_guess_uses_nearest_same_day_item(con):
    from footage import places
    day = 86400 * 19000
    add(con, "far.jpg", day + 3600, lat=1.0, lon=1.0, loc_src="gps")
    near = add(con, "near.jpg", day + 7200 * 5, lat=37.0, lon=-8.6, loc_src="gps")
    cam = add(con, "cam.jpg", day + 7200 * 6)
    other_day = add(con, "other.jpg", day + 86400 * 2)
    copied = add(con, "copied.jpg", day + 7200 * 6, taken_src="mtime")
    no = add(con, "no.jpg", day + 7200 * 6, loc_rejected=1)
    places.update(con, Gaz())
    got = {r["id"]: r for r in con.execute("SELECT * FROM media")}
    assert (got[cam]["lat"], got[cam]["loc_src"], got[cam]["loc_from"]) == (37.0, "guess", near)
    assert "Portugal" in got[cam]["place"]
    assert all(got[i]["lat"] is None for i in (other_day, copied, no))
    con.execute("UPDATE media SET missing=1 WHERE id=?", (near,))
    places.update(con, Gaz())
    assert con.execute("SELECT lat FROM media WHERE id=?", (cam,)).fetchone()[0] == 1.0


def searcher(con, vec):
    from footage.search import Search
    s = Search(con)
    s._embed = lambda text: np.array(vec, np.float32)
    return s


def test_search_ranks_by_meaning_and_filters(con):
    a = add(con, "a.jpg", 1.6e9, vec=[1, 0], place="Lagos, Faro, Portugal")
    b = add(con, "b.jpg", 1.7e9, vec=[.8, .6])
    add(con, "c.jpg", 1.7e9, vec=[0, 1])
    s = searcher(con, [1, 0])
    assert [i["id"] for i in s.query("beach")["items"]] == [a, b]
    assert [i["id"] for i in s.query("beach", newest=True)["items"]] == [b, a]
    r = s.query("beach in Portugal")
    assert [i["id"] for i in r["items"]] == [a] and r["filters"] == [{"type": "place", "value": "Portugal"}]
    assert [i["id"] for i in s.query("beach 2023")["items"]] == [b]


def test_search_sees_new_and_reindexed_items(con):
    from footage import db
    a = add(con, "a.jpg", vec=[1, 0])
    s = searcher(con, [1, 0])
    assert len(s.query("x")["items"]) == 1
    b = add(con, "b.jpg", vec=[1, 0])
    assert {i["id"] for i in s.query("x")["items"]} == {a, b}
    con.execute("DELETE FROM frames WHERE media_id=?", (a,))
    db.bump(con, "vec_reset")
    assert {i["id"] for i in s.query("x")["items"]} == {b}


def test_scan_ignores_unmounted_drive(con, tmp_path):
    from footage.index import scan
    lib = tmp_path / "lib"
    (lib / "@eaDir").mkdir(parents=True)
    (lib / "@eaDir" / "x.jpg").write_bytes(b"1")
    (lib / "a.jpg").write_bytes(b"1")
    (lib / "b.jpg").write_bytes(b"1")
    assert scan(con, [str(lib)]) == (2, 0, 0)
    (lib / "a.jpg").unlink()
    assert scan(con, [str(lib)]) == (0, 0, 1)
    (lib / "b.jpg").unlink()
    assert scan(con, [str(lib)]) == (0, 0, 0)
    assert con.execute("SELECT COUNT(*) FROM media WHERE missing=0").fetchone()[0] == 1


def test_faces_group_and_merge(con):
    from footage.index import People
    p = People(con, 0.45)
    a = p.assign(np.array([1, 0, 0], np.float32), True)
    assert p.assign(np.array([.9, .43, 0], np.float32), True) == a
    assert p.assign(np.array([0, 0, 1], np.float32), False) is None
    assert p.assign(np.array([0, 0, 1], np.float32), True) != a


def test_api(con):
    from fastapi.testclient import TestClient
    from footage.server import create_app
    a = add(con, "a.jpg", 5.0, vec=[1, 0])
    c = TestClient(create_app())
    assert c.get("/api/search").json()["total"] == 1
    assert c.post(f"/api/media/{a}", json={"favorite": True, "keywords": ["boat"]}).json()["tags"]["keyword"] == ["boat"]
    b = c.post("/api/pins", json={"title": "T", "items": [{"id": a, "t": 1}]}).json()["id"]
    assert c.get("/api/pins").json()[0]["items"][0]["id"] == a
    assert c.delete(f"/api/pins/{b}").status_code == 200
    assert c.get("/api/search", headers={"host": "evil.example"}).status_code == 400
    assert c.post(f"/api/media/{a}", json={}, headers={"sec-fetch-site": "cross-site"}).status_code == 403
    locked = TestClient(create_app("pw"))
    assert locked.get("/api/search").status_code == 401
    assert locked.get("/api/search", auth=("x", "pw")).status_code == 200


def test_parallel_requests(con):
    from concurrent.futures import ThreadPoolExecutor
    from fastapi.testclient import TestClient
    from footage.server import create_app
    ids = [add(con, f"{i}.jpg", float(i), vec=[1, 0]) for i in range(20)]
    c = TestClient(create_app())
    with ThreadPoolExecutor(12) as ex:
        assert all(r.status_code == 200 for r in ex.map(lambda i: c.get(f"/api/media/{ids[i % 20]}"), range(300)))


def test_people_page_and_naming(con):
    from fastapi.testclient import TestClient
    from footage.server import create_app
    a, b = add(con, "a.jpg", vec=[1, 0]), add(con, "b.jpg", vec=[1, 0])
    for pid in (1, 2):
        con.execute("INSERT INTO people(id) VALUES(?)", (pid,))
    con.execute("UPDATE media SET faces=1")
    for mid, pid in ((a, 1), (b, 1), (a, 2), (b, 2)):
        con.execute("INSERT INTO facelist(media_id, person_id, quality) VALUES(?,?,1)", (mid, pid))
    con.commit()
    c = TestClient(create_app())
    assert len(c.get("/api/people").json()) == 2
    c.post("/api/people/1", json={"name": "Ana"})
    assert c.post("/api/people/2", json={"name": "ana"}).json() == {"id": 1, "name": "ana", "merged": True}
    assert [p["items"] for p in c.get("/api/people").json()] == [2]
    assert c.get("/api/search", params={"person": "Ana"}).json()["total"] == 2


def test_local_only_is_enforced(con, tmp_path):
    from fastapi.testclient import TestClient
    from footage import config
    from footage.server import create_app
    csp = TestClient(create_app()).get("/").headers["content-security-policy"]
    assert "default-src 'self'" in csp and "http" not in csp
    with pytest.raises(SystemExit):
        config.fetch("https://example.com/x", tmp_path / "x")
    for bad in ('ollama_url = "http://192.168.1.5:11434"', 'story_model = "qwen3-vl:235b-cloud"'):
        (config.HOME / "config.toml").write_text(bad)
        with pytest.raises(SystemExit):
            config.load()


def local(app):
    from fastapi.testclient import TestClient
    return TestClient(app, client=("127.0.0.1", 5000))


def test_setup_folders_and_settings(con, tmp_path):
    from fastapi.testclient import TestClient
    from footage import config, db
    from footage.server import create_app
    app = create_app()
    assert TestClient(app).get("/api/setup").status_code == 403  # another device
    c = local(app)
    lib = tmp_path / "lib"
    (lib / "sub").mkdir(parents=True)
    assert c.post("/api/setup/start", json={}).status_code == 400
    assert c.post("/api/setup/folders", json={"path": str(tmp_path / "nope")}).status_code == 400
    assert c.post("/api/setup/folders", json={"path": str(lib / "sub")}).status_code == 200
    assert [f["path"] for f in c.post("/api/setup/folders", json={"path": str(lib)}).json()["folders"]] == [str(lib)]
    assert c.post("/api/setup/folders", json={"path": str(lib / "sub")}).status_code == 400
    assert [f["name"] for f in c.get("/api/setup/browse", params={"path": str(lib)}).json()["folders"]] == ["sub"]
    s = c.post("/api/setup/settings", json={"search": "best", "describe": "all"}).json()
    assert s["settings"]["search"] == "best" and s["rebuild"] and config.load()["story_photos"] is True
    assert c.post("/api/setup/settings", json={"story_model": "x:1b-cloud"}).status_code == 400
    assert config.load()["story_model"] != "x:1b-cloud"
    con.execute("INSERT INTO media(path, folder, name, scrub) VALUES(?,?,?,1)", (str(lib / "a.jpg"), str(lib), "a.jpg"))
    con.commit()
    assert c.post("/api/setup/folders/remove", json={"path": str(lib)}).json()["counts"]["total"] == 0


def test_only_one_indexer(con):
    from footage import index
    assert not index.is_running()
    held = index._claim()
    assert index.is_running()
    with pytest.raises(SystemExit):
        index.run([])
    held.close()
    assert not index.is_running()


def test_groups_merged_in_the_app_while_indexing(con):
    from footage.index import People, merge_people
    a = add(con, "a.jpg", vec=[1, 0])
    p = People(con, 0.45)
    e1, e2 = np.array([1, 0, 0], np.float32), np.array([0, 1, 0], np.float32)
    x, y = p.assign(e1, True), p.assign(e2, True)
    for pid, e in ((x, e1), (y, e2)):
        con.execute("INSERT INTO facelist(media_id, person_id, quality, emb) VALUES(?,?,1,?)", (a, pid, e.tobytes()))
    merge_people(con, y, x)
    assert p.assign(e2, True) == x


def test_hidden_people(con):
    from fastapi.testclient import TestClient
    from footage.index import People
    from footage.server import create_app
    a, b = add(con, "a.jpg", vec=[1, 0]), add(con, "b.jpg", vec=[1, 0])
    e = np.array([1, 0, 0], np.float32)
    near = np.array([.8, .6, 0], np.float32)
    for pid, emb in ((1, e), (2, near)):
        con.execute("INSERT INTO people(id) VALUES(?)", (pid,))
        for mid in (a, b):
            con.execute("INSERT INTO facelist(media_id, person_id, quality, emb) VALUES(?,?,1,?)", (mid, pid, emb.tobytes()))
    con.commit()
    c = TestClient(create_app())
    ids = lambda **kw: [p["id"] for p in c.get("/api/people", params=kw).json()]
    c.post("/api/people/1/hidden", json={"hidden": True})
    assert ids() == [2] and ids(hidden=True) == [1]
    assert [p["id"] for p in c.get(f"/api/media/{a}").json()["people"]] == [2]
    assert c.get("/api/search").json()["total"] == 2  # photos stay in the library
    p = People(con, 0.45)
    assert p.assign(e, True) == 1  # new photos of them stay hidden
    p.tidy()
    con.commit()
    assert ids() == [2] and ids(hidden=True) == [1]  # not merged with someone visible
    c.post("/api/people/1/hidden", json={"hidden": False})
    assert sorted(ids()) == [1, 2]


def test_older_index_is_upgraded(tmp_path, monkeypatch):
    import sqlite3
    from footage import config, db
    monkeypatch.setattr(config, "HOME", tmp_path)
    old = sqlite3.connect(tmp_path / "index.db")
    old.execute("CREATE TABLE people(id INTEGER PRIMARY KEY, name TEXT)")
    old.execute("INSERT INTO people VALUES(1, 'Ana')")
    old.commit()
    old.close()
    assert tuple(db.connect().execute("SELECT name, hidden FROM people").fetchone()) == ("Ana", 0)


def test_location_guess_across_days(con):
    from footage import places
    day, h = 86400 * 19000, 3600
    a = add(con, "a.jpg", day + 23 * h, lat=37.0, lon=-8.6, loc_src="gps")
    late = add(con, "late.jpg", day + 26 * h)  # after midnight
    middle = add(con, "middle.jpg", day + 48 * h)
    add(con, "b.jpg", day + 75 * h, lat=37.1, lon=-8.7, loc_src="gps")
    moving = add(con, "moving.jpg", day + 100 * h)
    add(con, "far.jpg", day + 130 * h, lat=45.0, lon=-73.0, loc_src="gps")
    after = add(con, "after.jpg", day + 200 * h)
    meme = add(con, "meme.jpg", day + 24 * h, unreal="meme")
    places.update(con, Gaz())
    got = {r["id"]: r["loc_from"] for r in con.execute("SELECT id, loc_from FROM media")}
    assert got[late] == a and got[middle] == a
    assert got[moving] is None and got[after] is None and got[meme] is None


def test_hiding_unreal_pictures(con, monkeypatch):
    from footage import unreal
    from footage.server import create_app
    real, fake = [1, 0], [0, 1]
    monkeypatch.setattr(unreal, "Judge", lambda texts: type("J", (), {"label": lambda s, v: "meme" if v[1] > v[0] else None})())
    photo = add(con, "photo.jpg", vec=real, meaning=1)
    meme = add(con, "meme.jpg", vec=fake, meaning=1)
    camera = add(con, "camera.jpg", vec=fake, meaning=1, camera="Apple iPhone 14")
    gps = add(con, "gps.jpg", vec=fake, meaning=1, lat=1.0, lon=1.0, loc_src="gps", place="x")
    shot = add(con, "shot.png", vec=real, meaning=1, screenshot=1)
    c = local(create_app())
    ids = lambda **kw: {i["id"] for i in c.get("/api/search", params=kw).json()["items"]}
    assert len(ids()) == 5
    s = c.post("/api/setup/hide-unreal", json={"on": True}).json()
    assert s["unreal"] == 2 and ids() == {photo, camera, gps}
    assert ids(kind="unreal") == {meme, shot} and ids(kind="screenshot") == {shot} and len(ids(hidden=True)) == 5
    c.post(f"/api/media/{meme}", json={"real": True})
    assert ids() == {photo, camera, gps, meme}
    c.post("/api/setup/hide-unreal", json={"on": False})
    assert len(ids()) == 5


def test_scan_explains_an_empty_folder(con, tmp_path):
    from footage import db
    from footage.index import scan
    lib = tmp_path / "lib"
    lib.mkdir()
    scan(con, [str(lib)])
    assert db.get_state(con, "scan:" + str(lib)) == {"files": 0, "errors": [], "found": 0, "cloud": 0, "other": []}
    (lib / "a.aae").write_bytes(b"1")
    (lib / "b.DNG").write_bytes(b"1")
    scan(con, [str(lib)])
    r = db.get_state(con, "scan:" + str(lib))
    assert r["files"] == 2 and sorted(r["other"]) == [".aae", ".dng"]


DAY = 86400
T0 = DAY * 19000


def at_home(con, days=30):
    return [add(con, f"home{d}.jpg", T0 + d * DAY + 40000, lat=45.52, lon=-122.67, loc_src="gps", place="Portland, Oregon, United States")
            for d in range(days)]


def test_vacations(con):
    from footage import sorter
    from footage.server import create_app
    at_home(con)
    start = T0 + 40 * DAY
    lagos = [add(con, f"l{i}.jpg", start + i * 9000, lat=37.1, lon=-8.67, loc_src="gps", place="Lagos, Faro, Portugal", vec=[1, 0]) for i in range(20)]
    porto = [add(con, f"p{i}.jpg", start + 3 * DAY + i * 5000, lat=41.15, lon=-8.61, loc_src="guess", place="Porto, Porto, Portugal", vec=[1, 0]) for i in range(6)]
    lost = add(con, "lost.jpg", start + 2 * DAY + 5)
    add(con, "copied.jpg", start + 2 * DAY + 6, taken_src="mtime")
    for i in range(8):  # one long day at the coast isn't a vacation
        add(con, f"day{i}.jpg", T0 + 60 * DAY + 30000 + i * 2000, lat=44.0, lon=-124.1, loc_src="gps", place="Florence, Oregon, United States")
    sorter.update(con)
    c = local(create_app())
    ts = c.get("/api/trips").json()
    assert [(t["area"], t["count"]) for t in ts] == [("Portugal", 27)] and "Portugal" in ts[0]["title"]
    t = c.get(f"/api/trips/{ts[0]['id']}").json()
    assert [(s["name"], len(s["ids"])) for s in t["sections"]] == [("Lagos", 20), ("Porto", 6), ("Place unknown", 1)]
    assert t["sections"][2]["ids"] == [lost]
    c.post(f"/api/trips/{ts[0]['id']}", json={"name": "Honeymoon"})
    sorter.update(con)
    assert c.get("/api/trips").json()[0]["title"] == "Honeymoon"
    c.post(f"/api/trips/{ts[0]['id']}", json={"dismissed": True})
    assert c.get("/api/trips").json() == []
    c.post("/api/places", json={"kind": "home", "spots": [{"lat": 37.1, "lon": -8.67}]})  # now home is in Portugal
    assert {t["area"] for t in c.get("/api/trips").json()} >= {"Oregon"} or c.get("/api/trips").json()


def test_boring_rules(con):
    from footage import sorter
    from footage.server import create_app
    office = dict(lat=45.5, lon=-122.6, loc_src="gps")
    receipt = add(con, "receipt.jpg", 1, vec=[1, 0], topic="receipts")
    loved = add(con, "loved.jpg", 2, vec=[1, 0], topic="receipts", favorite=1)
    friend = add(con, "friend.jpg", 3, vec=[1, 0], topic="groceries")
    desk = add(con, "desk.jpg", 4, vec=[1, 0], topic="", **office)
    party = add(con, "party.jpg", 5, vec=[1, 0], topic="", **office)
    con.execute("INSERT INTO people(id, name) VALUES(1, 'Ana')")
    con.executemany("INSERT INTO facelist(media_id, person_id, quality) VALUES(?,1,1)", [(friend,), (party,)])
    con.commit()
    sorter.update(con)
    app = create_app()
    app.state.search._embed = lambda text: np.array([1, 0], np.float32)
    c = local(app)
    ids = lambda **kw: {i["id"] for i in c.get("/api/search", params=kw).json()["items"]}
    assert ids(kind="boring") == {receipt} and ids() == {loved, friend, desk, party}
    c.post("/api/places", json={"kind": "boring", "spots": [{"lat": 45.5, "lon": -122.6}]})
    spot = next(p for t in c.get("/api/places").json()["towns"] for p in t["spots"])
    assert spot["mark"]["name"] == "a place in Portland"
    c.post(f"/api/places/{spot['mark']['id']}", json={"name": "the office"})
    assert ids(kind="boring") == {receipt, desk} and ids(kind="boring", why="at the office") == {desk}
    assert receipt not in ids(q="paper")
    c.post("/api/setup/switch", json={"boring_in_search": True})
    assert receipt in ids(q="paper") and receipt not in ids()
    c.post(f"/api/media/{receipt}", json={"boring": False})
    c.post(f"/api/media/{party}", json={"boring": True})
    sorter.update(con)
    assert ids(kind="boring") == {desk, party}


def test_events(con):
    from footage import sorter
    from footage.server import create_app
    cake = [add(con, f"c{i}.jpg", T0 + i * 600, topic="birthday", vec=[1, 0]) for i in range(5)]
    guest = add(con, "guest.jpg", T0 + 900, topic="", vec=[1, 0])
    add(con, "single.jpg", T0 + 9 * DAY, topic="birthday", vec=[1, 0])
    sorter.update(con)
    c = local(create_app())
    e = c.get("/api/events").json()
    assert len(e) == 1 and e[0]["count"] == 6
    assert {i["id"] for i in c.get("/api/search", params={"event": e[0]["id"]}).json()["items"]} == {*cake, guest}
    c.post(f"/api/events/{e[0]['id']}", json={"name": "Leo turns 5"})
    sorter.update(con)
    assert c.get("/api/events").json()[0]["name"] == "Leo turns 5"
    c.post(f"/api/events/{e[0]['id']}", json={"dismissed": True})
    sorter.update(con)
    assert c.get("/api/events").json() == []


def test_cleanup_groups(con, tmp_path):
    from footage import cleanup
    from footage.server import create_app
    look = dict(phash=12345, contrast=50.0, sharp=300.0, bright=100.0, width=4000, height=3000)
    a = add(con, "a.jpg", T0, vec=[1, 0], camera="Apple iPhone", **look)
    small = add(con, "a-small.jpg", T0, vec=[1, 0], **{**look, "phash": 12344, "width": 1000, "height": 750})
    add(con, "other.jpg", T0, vec=[0, 1], **{**look, "phash": 2**62})
    b1 = add(con, "b1.jpg", T0 + 500, vec=[1, 0], **{**look, "phash": 1})
    b2 = add(con, "b2.jpg", T0 + 503, vec=[1, 0], **{**look, "phash": 1, "sharp": 900.0})
    add(con, "b3.jpg", T0 + 506, vec=[0, 1], **{**look, "phash": 1})
    x, y = tmp_path / "x.mov", tmp_path / "y.mov"
    for f in (x, y):
        f.write_bytes(b"same")
    v = [add(con, f.name, T0 + 9000 * k, kind="video") for k, f in enumerate((x, y), 1)]
    con.executemany("UPDATE media SET path=?, size=4 WHERE id=?", [(str(x), v[0]), (str(y), v[1])])
    con.commit()
    cleanup.exact_copies(con)
    d = {tuple(sorted(g["ids"])): g for g in cleanup.duplicates(con)}
    assert set(d) == {(a, small), tuple(v)} and d[(a, small)]["keep"] == a and d[tuple(v)]["exact"] and not d[(a, small)]["exact"]
    s = cleanup.similar_shots(con)
    assert [(sorted(g["ids"]), g["keep"]) for g in s] == [([b1, b2], b2)]
    blurry = add(con, "blurry.jpg", T0 + 1, **{**look, "sharp": 3.0, "phash": 7})
    c = local(create_app())
    assert [i["id"] for i in c.get("/api/cleanup/bad").json()["items"]] == [blurry]
    assert c.get("/api/cleanup/large").json()["total"] == 2
    c.post("/api/many", json={"ids": [b1, b2], "group_ok": True})
    assert c.get("/api/cleanup/similar").json()["total"] == 0


def test_albums_and_export(con, tmp_path):
    import time
    from footage import db
    from footage.server import create_app
    lib, out = tmp_path / "lib", tmp_path / "out"
    lib.mkdir(), out.mkdir()
    ids = []
    for d in ("one", "two"):
        (lib / d).mkdir()
        (lib / d / "same.jpg").write_bytes(d.encode())
        i = add(con, f"{d}.jpg", vec=[1, 0])
        con.execute("UPDATE media SET path=? WHERE id=?", (str(lib / d / "same.jpg"), i))
        ids.append(i)
    db.set_state(con, "roots", [str(lib)])
    con.commit()
    c = local(create_app())
    al = c.post("/api/albums", json={"name": "Best"}).json()["id"]
    c.post(f"/api/albums/{al}", json={"add": ids})
    assert c.get("/api/search", params={"album": al}).json()["total"] == 2 and c.get("/api/albums").json()[0]["count"] == 2
    assert c.post("/api/setup/export", json={"ids": ids, "name": "x", "path": str(lib)}).status_code == 400
    for _ in range(2):  # the second time copies nothing new
        c.post("/api/setup/export", json={"ids": ids, "name": "My: trip/1", "path": str(out)})
        while c.get("/api/setup/export").json()["running"]:
            time.sleep(.01)
    assert sorted(p.name for p in (out / "My trip1").iterdir()) == ["same (2).jpg", "same.jpg"]
    assert (lib / "one" / "same.jpg").read_bytes() == b"one"


def test_highlights_are_varied(con):
    from footage import sorter
    ids = []
    for i in range(40):
        v = np.zeros(8)
        v[i % 8] = 1
        ids.append(add(con, f"{i}.jpg", T0 + i * 1000, vec=v, sharp=100.0 + i, bright=100.0, favorite=int(i == 3)))
    h = sorter.highlights(con, ids)
    assert ids[3] in h and 4 <= len(h) <= 8 and h == sorted(h)


def test_pause_stops_slow_steps(con, monkeypatch):
    import sys
    import time
    from footage import setup
    r = setup.Runner()
    real = setup.subprocess.Popen
    slow = [sys.executable, "-c", "import subprocess,sys,time; subprocess.run([sys.executable, '-c', 'import time; time.sleep(60)'])"]
    started = []

    class Fake(real):  # replaces only the app's own commands, not the one that stops them
        def __init__(self, cmd, **kw):
            if "footage" in cmd:
                started.append(1)
                cmd, kw = slow, {**kw, "cwd": None}
            super().__init__(cmd, **kw)

    monkeypatch.setattr(setup.subprocess, "Popen", Fake)
    r.start([["setup"], ["index"]])
    time.sleep(1)
    t = time.time()
    r.pause(grace=0.5)
    r.thread.join(20)
    assert not r.busy() and time.time() - t < 15
    assert len(started) == 1 and r.failed is None  # the next step doesn't start, and it isn't reported as a problem


def test_pause_during_startup_is_kept(con, monkeypatch):
    from footage import db, index
    monkeypatch.setenv("FOOTAGE_RUNNER", "1")
    db.set_state(con, "stop", True)
    con.commit()
    monkeypatch.setattr(index, "_main_pass", lambda *a: pytest.fail("should have paused"))
    add(con, "a.jpg", vec=[1, 0])
    index.run([str(index.config.HOME)])


def test_online_only_files_wait(con, tmp_path, monkeypatch):
    from footage import db, media
    from footage.index import scan
    lib = tmp_path / "lib"
    lib.mkdir()
    (lib / "a.jpg").write_bytes(b"1")
    monkeypatch.setattr(media, "online_only", lambda s: True)
    assert scan(con, [str(lib)])[0] == 0 and db.get_state(con, "scan:" + str(lib))["cloud"] == 1
    monkeypatch.setattr(media, "online_only", lambda s: False)
    assert scan(con, [str(lib)])[0] == 1


def test_log_has_times(tmp_path):
    import io
    import re
    from footage.setup import Runner
    out = io.StringIO()
    Runner()._copy(iter(["Scan: 1 new\n", "\n", "x 10%|#\n", "x 11%|#\n", "bos_token_id\n", "Finished.\n"]), out)
    lines = out.getvalue().splitlines()
    assert len(lines) == 3 and all(re.match(r"\d\d:\d\d:\d\d  \S", l) for l in lines)


def test_places_are_named_and_grouped(con):
    from footage import places
    from footage.server import create_app
    for k, (lat, lon) in enumerate(((45.52, -122.68), (45.50, -122.65), (38.71, -9.14))):  # two spots in Portland, one in Lisbon
        for i in range(6):
            add(con, f"{k}-{i}.jpg", T0 + i * DAY + 40000, lat=lat, lon=lon, loc_src="gps", vec=[1, 0])
    assert places.pending(con)
    c = local(create_app())
    towns = lambda: {t["name"]: t["spots"] for t in c.get("/api/places").json()["towns"]}
    assert {k: len(v) for k, v in towns().items()} == {"Portland, Oregon, United States": 2, "Lisbon, Portugal": 1}  # named before indexing finishes
    places.update(con)
    assert not places.pending(con) and con.execute("SELECT COUNT(DISTINCT place) FROM media").fetchone()[0] == 2
    pdx = towns()["Portland, Oregon, United States"]
    c.post("/api/places", json={"kind": "boring", "spots": pdx})
    assert [p["mark"]["kind"] for p in towns()["Portland, Oregon, United States"]] == ["boring", "boring"]
    assert [b["why"] for b in c.get("/api/boring").json()] == ["at a place in Portland"]  # one entry, not two
    c.post("/api/places", json={"kind": None, "spots": pdx[:1]})
    assert [bool(p["mark"]) for p in towns()["Portland, Oregon, United States"]].count(True) == 1


def test_finding_copies_never_reads_long_videos_or_cloud_files(con, tmp_path, monkeypatch):
    from footage import cleanup, media
    big = 200 << 20
    names = ["a.mov", "b.mov", "c.mov", "cloud.mov"]
    ids = []
    for n in names:
        with open(tmp_path / n, "wb") as f:
            f.truncate(big)
            if n == "c.mov":
                f.seek(big - 10)
                f.write(b"different")
        i = add(con, n, kind="video")
        con.execute("UPDATE media SET path=?, size=? WHERE id=?", (str(tmp_path / n), big, i))
        ids.append(i)
    con.commit()
    read = []
    real_open = open

    def counting(path, mode="r", *a, **k):
        f = real_open(path, mode, *a, **k)
        if str(path).endswith(".mov"):
            read.append(str(path))
            inner = f.read
            class F:
                def __enter__(s): return s
                def __exit__(s, *x): f.close()
                def seek(s, n): return f.seek(n)
                def read(s, n=-1):
                    b = inner(n)
                    read.append(len(b))
                    return b
            return F()
        return f

    monkeypatch.setattr("builtins.open", counting)
    monkeypatch.setattr(media, "online_only", lambda st: st.st_ino == (tmp_path / "cloud.mov").stat().st_ino)
    cleanup.exact_copies(con)
    monkeypatch.undo()
    assert sum(x for x in read if isinstance(x, int)) < 10 << 20 and not any("cloud" in str(x) for x in read)
    d = dict(con.execute("SELECT id, digest FROM media").fetchall())
    assert d[ids[0]] == d[ids[1]] != d[ids[2]] and d[ids[3]] is None


def test_pause_works_while_finding_copies(con):
    from footage import cleanup, db, index
    for n in "ab":
        i = add(con, n + ".jpg")
        con.execute("UPDATE media SET size=5 WHERE id=?", (i,))
    db.set_state(con, "stop", True)
    con.commit()
    with pytest.raises(index.Paused):
        cleanup.exact_copies(con, lambda: index._check_pause(con))


def day(s):
    from datetime import datetime
    from footage.dates import wall
    return wall(datetime.fromisoformat(s))


def test_dates_from_names():
    from footage.dates import from_name
    assert from_name("IMG-20230513-WA0001.jpg") == day("2023-05-13 12:00")
    assert from_name("Screenshot 2024-02-03 at 10.11.12.png") == day("2024-02-03 10:11:12")
    assert from_name("PXL_20230513_145600123.jpg") in (day("2023-05-13 14:56"), day("2023-05-13 12:00"))
    assert from_name("IMG_1234.HEIC") is None and from_name("20239999.jpg") is None and from_name("1620231305123.jpg") is None


def test_dates_inside_files(tmp_path):
    import json
    import os
    from PIL import Image
    from footage import media
    im = Image.new("RGB", (60, 40))
    ex = Image.Exif()
    ex[0x0132] = "2019:01:02 03:04:05"
    im.save(tmp_path / "saved.jpg", exif=ex)
    im.save(tmp_path / "xmp.jpg", xmp=b'<x xmlns="a" photoshop:DateCreated="2018-07-08T09:10:11"/>')
    im.save(tmp_path / "export.jpg")
    (tmp_path / "export.jpg.json").write_text(json.dumps({"photoTakenTime": {"timestamp": "1500000000"}}))
    im.save(tmp_path / "plain.jpg")
    os.utime(tmp_path / "plain.jpg", (1.4e9, 1.4e9))
    got = {n: media.read_meta(str(tmp_path / f"{n}.jpg"), "photo", None) for n in ("saved", "xmp", "export", "plain")}
    assert (got["saved"]["taken"], got["saved"]["taken_src"]) == (day("2019-01-02 03:04:05"), "embedded")
    assert got["xmp"]["taken"] == day("2018-07-08 09:10:11")
    assert got["export"]["taken_src"] == "sidecar" and abs(got["export"]["taken"] - 1.5e9) < 86400
    assert got["plain"]["taken_src"] == "mtime" and abs(got["plain"]["taken"] - 1.4e9) < 86400


def test_download_day_is_not_a_photo_date(con):
    from footage import dates, places, sorter
    from footage.server import create_app
    now = T0 + 900 * DAY
    lost = [add(con, f"saved{i}x.jpg", now + i, vec=[1, 0], taken_src="mtime", file_date=now + i) for i in range(20)]
    old = add(con, "scan.jpg", T0, vec=[1, 0], taken_src="mtime", file_date=T0)
    add(con, "IMG_1230.HEIC", T0 + 100 * DAY, vec=[1, 0])
    between = add(con, "IMG_1235.JPG", now, vec=[1, 0], taken_src="mtime", file_date=now)
    add(con, "IMG_1240.HEIC", T0 + 100 * DAY + 3600, vec=[1, 0])
    live = add(con, "IMG_1230.MOV", now, kind="video", vec=[1, 0], taken_src="mtime", file_date=now)
    wrapped = add(con, "IMG_5000.JPG", now, vec=[1, 0], taken_src="mtime", file_date=now)
    dates.update(con)
    got = {r["id"]: (r["taken"], r["taken_src"]) for r in con.execute("SELECT id, taken, taken_src FROM media")}
    assert all(got[i] == (None, "unknown") for i in (*lost, wrapped)) and got[old] == (T0, "mtime")
    assert got[between] == (T0 + 100 * DAY + 1800, "sequence") and got[live] == (T0 + 100 * DAY, "pair")
    assert dates.update(con) == 0
    places.update(con)
    sorter.update(con)
    c = local(create_app())
    order = [i["id"] for i in c.get("/api/search").json()["items"]]
    assert set(order[-21:]) == {*lost, wrapped}  # last, not first
    assert c.get(f"/api/media/{lost[0]}/around").status_code == 200 and c.get(f"/api/media/{lost[0]}").json()["taken"] is None
    assert c.post("/api/many", json={"ids": lost[:2], "date": "nonsense"}).status_code == 400
    c.post("/api/many", json={"ids": lost[:2], "date": "2020-02-03"})
    dates.update(con)
    r = con.execute("SELECT taken, taken_src FROM media WHERE id=?", (lost[0],)).fetchone()
    assert tuple(r) == (day("2020-02-03 12:00"), "manual")


def test_old_indexes_get_new_dates(con, tmp_path, monkeypatch):
    from PIL import Image
    from footage import dates, media
    ex = Image.Exif()
    ex[0x0132] = "2019:01:02 03:04:05"
    Image.new("RGB", (60, 40)).save(tmp_path / "saved.jpg", exif=ex)
    i = add(con, "saved.jpg", T0, vec=[1, 0], taken_src="mtime")
    con.execute("UPDATE media SET path=? WHERE id=?", (str(tmp_path / "saved.jpg"), i))
    con.commit()
    src = lambda: con.execute("SELECT taken_src FROM media WHERE id=?", (i,)).fetchone()[0]
    monkeypatch.setattr(media, "online_only", lambda st: True)
    dates.reread(con, None)
    dates.update(con)
    assert src() == "mtime"
    monkeypatch.setattr(media, "online_only", lambda st: False)
    dates.reread(con, None)
    assert src() == "embedded"
    assert dates.reread(con, None) == 0


def test_wrong_camera_clock(con):
    from footage import dates
    from footage.server import create_app
    kw = dict(camera="Canon EOS", width=6000, height=4000, file_date=T0)
    a = add(con, "a.jpg", T0, vec=[1, 0], **kw)
    b = add(con, "b.jpg", T0 + 5 * DAY, vec=[1, 0], **kw)
    phone = add(con, "p.jpg", T0, vec=[1, 0], camera="Phone")
    mine = add(con, "m.jpg", T0 + 7, vec=[1, 0], **{**kw, "taken_src": "manual"}, clock=T0)
    dead = add(con, "d.jpg", T0, vec=[1, 0], **{**kw, "taken_src": "mtime"}, clock=day("1980-01-01 00:01"))
    dates.update(con)
    c = local(create_app())
    taken = lambda i: con.execute("SELECT taken FROM media WHERE id=?", (i,)).fetchone()[0]
    iso = lambda t: __import__("datetime").datetime.fromtimestamp(t, __import__("datetime").timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    assert taken(dead) == T0
    shift = 400 * DAY + 3600
    assert c.post("/api/clocks", json={"id": a, "correct": iso(T0 + shift)}).status_code == 200
    for _ in range(2):  # applying again changes nothing
        assert (taken(a), taken(b), taken(phone), taken(mine)) == (T0 + shift, T0 + 5 * DAY + shift, T0, T0 + 7)
        dates.update(con)
    # A second correction for part of the dates, measured from what the camera wrote
    r = {"start": "1979-12-31", "end": "1980-01-02"}
    assert c.post("/api/clocks", json={"id": a, "correct": iso(T0), **r}).status_code == 400
    c.post("/api/clocks", json={"id": dead, "correct": "2020-05-05T10:00:00", **r})
    assert taken(dead) == day("2020-05-05 10:00") and taken(b) == T0 + 5 * DAY + shift
    cam = next(x for x in c.get("/api/clocks").json() if x["key"] == "Canon EOS")
    assert cam["count"] == 5 - 1 and len(cam["fixes"]) == 2
    for f in cam["fixes"]:
        c.delete(f"/api/clocks/{f['id']}")
    assert (taken(a), taken(b), taken(dead)) == (T0, T0 + 5 * DAY, T0)


def test_cameras_without_a_name_are_grouped_by_size(con):
    from footage import clocks, dates
    for i in range(6):
        add(con, f"{i}.jpg", T0 + i, vec=[1, 0], width=(4000, 3000)[i % 2], height=(3000, 4000)[i % 2])
    add(con, "other.jpg", T0, vec=[1, 0], width=100, height=100)
    dates.update(con)
    got = clocks.cameras(con)
    assert [(c["name"], c["count"]) for c in got] == [("Unnamed camera, 4000 × 3000 photos", 6)]


def _two_cameras(con, right):
    """60 days of phone photos that each look different, and a camera that was along on 20 of them.
    right(day) says whether the camera's clock was right then. If not, it's 100 days off."""
    from footage import dates, match, places
    rng = np.random.default_rng(3)
    look = rng.normal(size=(300, 32))
    shot = lambda d: (lambda v: v / np.linalg.norm(v))(look[d] + rng.normal(size=32) * .8)
    cam = {}
    for d in range(60):
        for i in range(6):
            add(con, f"p{d}-{i}.jpg", T0 + d * DAY + i * 600, vec=shot(d), camera="Apple iPhone", lat=float(d % 50), lon=5.0, loc_src="gps")
    for d in range(0, 60, 3):
        real = d if right(d) else d + 100
        cam[d] = [add(con, f"c{d}-{i}.jpg", T0 + d * DAY + i * 500, vec=shot(real), camera="Canon EOS") for i in range(4)]
    dates.update(con)
    match.update(con)
    places.update(con, Gaz())
    get = {r["id"]: r for r in con.execute("SELECT * FROM media")}
    return {d: [get[i] for i in ids] for d, ids in cam.items()}


def test_camera_with_the_right_clock_gets_places(con):
    from footage import clocks
    got = [r for rs in _two_cameras(con, lambda d: True).values() for r in rs]
    assert all(r["loc_src"] == "guess" and .5 <= r["loc_conf"] <= 1 for r in got)
    assert not any(c["suspect"] for c in clocks.cameras(con))


def test_camera_with_the_wrong_clock_is_left_out(con):
    from footage import clocks, dates, match, places
    got = [r for rs in _two_cameras(con, lambda d: False).values() for r in rs]
    assert np.mean([r["loc_src"] is None for r in got]) >= .9
    assert [c["name"] for c in clocks.cameras(con) if c["suspect"]] == ["Canon EOS"]
    # Once the user corrects the clock, its photos count again.
    con.execute("INSERT INTO clock_fixes(camera, shift) VALUES('Canon EOS', 60)")
    dates.update(con)
    match.update(con)
    places.update(con, Gaz())
    assert con.execute("SELECT COUNT(*) FROM media WHERE camera='Canon EOS' AND loc_src='guess'").fetchone()[0] == len(got)


def test_clock_that_was_fixed_halfway(con):
    got = _two_cameras(con, lambda d: d >= 30)
    part = lambda f: np.mean([r["loc_src"] == "guess" for d, rs in got.items() if f(d) for r in rs])
    assert part(lambda d: d < 21) <= .2 and part(lambda d: d > 39) >= .8


def test_wrong_camera_keeps_its_own_event(con):
    from footage import sorter
    ph = [add(con, f"p{i}.jpg", T0 + i * 60, vec=[1, 0], topic="birthday", camera="Apple iPhone") for i in range(5)]
    cam = [add(con, f"c{i}.jpg", T0 + i * 60, vec=[1, 0], topic="birthday", camera="Canon", match=.1) for i in range(5)]
    sorter.update_events(con)
    ev = lambda ids: {con.execute("SELECT event FROM media WHERE id=?", (i,)).fetchone()[0] for i in ids}
    assert len(ev(ph)) == len(ev(cam)) == 1 and ev(ph) != ev(cam) and None not in ev(ph) | ev(cam)
    con.execute("UPDATE media SET match=.8 WHERE camera='Canon'")
    sorter.update_events(con)
    assert ev(ph) == ev(cam)


def test_albums_and_vacations_appear_in_search(con):
    from footage.server import create_app
    for i in range(4):
        add(con, f"{i}.jpg", T0 + i * 60, vec=[1, 0], trip=7, place="Lagos, Faro, Portugal", lat=37.0, lon=-8.0, loc_src="gps")
    con.execute("INSERT INTO trips VALUES(7, ?, ?, 'Summer', 'Portugal')", (T0, T0 + 240))
    con.commit()
    c = local(create_app())
    al = c.post("/api/albums", json={"name": "Anna’s Café"}).json()["id"]
    c.post(f"/api/albums/{al}", json={"add": [1, 2]})
    find = lambda q: [(x["type"], x["id"], x["count"]) for x in c.get("/api/named", params={"q": q}).json()]
    assert find("portugal") == find("trip to Lagos") == find("summer") == find("Portu") == [("trip", 7, 4)]
    assert find("annas cafe") == find("café") == [("album", al, 2)]
    assert find("portugal dog") == find("trip") == find("") == find("zebra") == []
