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
    assert db.get_state(con, "scan:" + str(lib)) == {"files": 0, "errors": [], "found": 0, "other": []}
    (lib / "a.aae").write_bytes(b"1")
    (lib / "b.DNG").write_bytes(b"1")
    scan(con, [str(lib)])
    r = db.get_state(con, "scan:" + str(lib))
    assert r["files"] == 2 and sorted(r["other"]) == [".aae", ".dng"]
