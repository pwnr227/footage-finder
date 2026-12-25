import json
import os
import sqlite3
import threading

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS media(
  id INTEGER PRIMARY KEY, path TEXT UNIQUE NOT NULL, folder TEXT, name TEXT, kind TEXT,
  size INT, mtime REAL, missing INT DEFAULT 0, error TEXT,
  taken REAL, taken_src TEXT, camera TEXT, width INT, height INT, duration REAL,
  lat REAL, lon REAL, loc_src TEXT, loc_from INT, loc_gap REAL, loc_rejected INT DEFAULT 0, place TEXT,
  hidden INT DEFAULT 0, favorite INT DEFAULT 0, screenshot INT DEFAULT 0, caption TEXT,
  scrub INT DEFAULT 0, tag INT DEFAULT 0, meaning INT DEFAULT 0, story INT DEFAULT 0, faces INT DEFAULT 0);
CREATE INDEX IF NOT EXISTS media_taken ON media(taken);
CREATE INDEX IF NOT EXISTS media_folder ON media(folder);
CREATE TABLE IF NOT EXISTS frames(
  id INTEGER PRIMARY KEY AUTOINCREMENT, media_id INT REFERENCES media(id) ON DELETE CASCADE,
  t REAL, file TEXT, emb BLOB);
CREATE INDEX IF NOT EXISTS frames_media ON frames(media_id, t);
CREATE TABLE IF NOT EXISTS tags(
  media_id INT REFERENCES media(id) ON DELETE CASCADE, type TEXT, name TEXT, score REAL,
  UNIQUE(media_id, type, name));
CREATE TABLE IF NOT EXISTS speech(media_id INT REFERENCES media(id) ON DELETE CASCADE, t REAL, text TEXT);
CREATE INDEX IF NOT EXISTS speech_media ON speech(media_id);
CREATE TABLE IF NOT EXISTS people(id INTEGER PRIMARY KEY, name TEXT, hidden INT DEFAULT 0);
CREATE TABLE IF NOT EXISTS facelist(
  id INTEGER PRIMARY KEY, media_id INT REFERENCES media(id) ON DELETE CASCADE,
  frame_id INT REFERENCES frames(id) ON DELETE CASCADE, person_id INT REFERENCES people(id),
  x REAL, y REAL, w REAL, h REAL, quality REAL, full_quality INT, emb BLOB);
CREATE INDEX IF NOT EXISTS face_person ON facelist(person_id);
CREATE INDEX IF NOT EXISTS face_media ON facelist(media_id);
CREATE TABLE IF NOT EXISTS boards(id INTEGER PRIMARY KEY, title TEXT, created REAL);
CREATE TABLE IF NOT EXISTS pins(
  board_id INT REFERENCES boards(id) ON DELETE CASCADE,
  media_id INT REFERENCES media(id) ON DELETE CASCADE, t REAL, note TEXT);
CREATE TABLE IF NOT EXISTS spots(id INTEGER PRIMARY KEY, kind TEXT, name TEXT, lat REAL, lon REAL);
CREATE TABLE IF NOT EXISTS trips(id INTEGER PRIMARY KEY, start REAL, end REAL, title TEXT, area TEXT);
CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, start REAL, end REAL, kind TEXT, name TEXT, dismissed INT DEFAULT 0);
CREATE TABLE IF NOT EXISTS albums(id INTEGER PRIMARY KEY, name TEXT, created REAL);
CREATE TABLE IF NOT EXISTS album_items(
  album_id INT REFERENCES albums(id) ON DELETE CASCADE, media_id INT REFERENCES media(id) ON DELETE CASCADE, UNIQUE(album_id, media_id));
CREATE TABLE IF NOT EXISTS trip_rules(start REAL, end REAL, name TEXT, dismissed INT DEFAULT 0);
CREATE TABLE IF NOT EXISTS clock_fixes(id INTEGER PRIMARY KEY AUTOINCREMENT, camera TEXT, lo REAL, hi REAL, shift REAL);
CREATE TABLE IF NOT EXISTS state(key TEXT PRIMARY KEY, value);
CREATE VIRTUAL TABLE IF NOT EXISTS words USING fts5(body, tokenize='porter unicode61 remove_diacritics 2');
"""


def connect() -> sqlite3.Connection:
    config.HOME.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(config.HOME / "index.db", timeout=60)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.execute("PRAGMA foreign_keys=ON")
    con.executescript(SCHEMA)
    for table, column in (("people", "hidden INT DEFAULT 0"), ("media", "unreal TEXT"), ("media", "judged INT DEFAULT 0"),
                          ("media", "real_ok INT DEFAULT 0"), ("media", "topic TEXT"), ("media", "boring TEXT"),
                          ("media", "boring_user INT"), ("media", "trip INT"), ("media", "event INT"), ("media", "phash INT"),
                          ("media", "sharp REAL"), ("media", "bright REAL"), ("media", "contrast REAL"), ("media", "digest BLOB"),
                          ("media", "bad_ok INT DEFAULT 0"), ("media", "group_ok INT DEFAULT 0"), ("media", "file_date REAL"), ("media", "date_version INT DEFAULT 0"), ("media", "clock REAL"),
                          ("media", "match REAL"), ("media", "loc_conf REAL")):  # added after the first release
        if column.split()[0] not in [r[1] for r in con.execute(f"PRAGMA table_info({table})")]:
            try:
                con.execute(f"ALTER TABLE {table} ADD COLUMN {column}")
            except sqlite3.OperationalError as e:
                if "duplicate" not in str(e):  # another thread got there first
                    raise
    return con


class PerThread:
    """Gives each web worker thread its own connection. Sharing one fails under parallel requests."""

    def __init__(self):
        self._local = threading.local()

    @property
    def con(self):
        if not hasattr(self._local, "con"):
            self._local.con = connect()
        return self._local.con

    def execute(self, *a):
        return self.con.execute(*a)

    def executemany(self, *a):
        return self.con.executemany(*a)

    def commit(self):
        self.con.commit()


def get_state(con, key, default=None):
    r = con.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
    return json.loads(r[0]) if r else default


def set_state(con, key, value):
    con.execute("INSERT OR REPLACE INTO state VALUES(?,?)", (key, json.dumps(value)))


def bump(con, key):
    set_state(con, key, get_state(con, key, 0) + 1)


UNREAL = "(m.unreal IS NOT NULL AND m.real_ok=0)"


# The user's own choice wins, and favorites are never boring.
BORING = "(m.favorite=0 AND COALESCE(m.boring_user, m.boring IS NOT NULL))"


def visible(con):
    """SQL for items to show by default. The media table must be called m."""
    return "m.hidden=0" + (f" AND NOT {UNREAL}" if get_state(con, "hide_unreal") else "")


def refresh_words(con, media_id):
    """Rebuild the keyword-search row for one item."""
    m = con.execute("SELECT name, folder, camera, caption, place FROM media WHERE id=?", (media_id,)).fetchone()
    con.execute("DELETE FROM words WHERE rowid=?", (media_id,))
    if not m:
        return
    parts = [m["name"], os.path.basename(m["folder"]), m["camera"], m["caption"], m["place"]]
    parts += [r[0] for r in con.execute("SELECT name FROM tags WHERE media_id=?", (media_id,))]
    parts += [r[0] for r in con.execute("SELECT text FROM speech WHERE media_id=?", (media_id,))]
    parts += [r[0] for r in con.execute(
        "SELECT DISTINCT p.name FROM facelist f JOIN people p ON p.id=f.person_id WHERE f.media_id=?", (media_id,))]
    body = " . ".join(p.replace("_", " ") for p in parts if p)
    con.execute("INSERT INTO words(rowid, body) VALUES(?,?)", (media_id, body))
