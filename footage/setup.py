"""Everything behind the Setup page: folders, settings, and the background indexer."""
import os
import shutil
import string
import subprocess
import sys
import threading
from pathlib import Path

from fastapi import APIRouter, Body, Depends, HTTPException, Request

from . import config, db, gpu, index, models, unreal

SEARCH = {"standard": config.DEFAULTS["siglip"], "best": "google/siglip2-so400m-patch14-384"}
SPEECH = {"off": "", "standard": "base", "better": "small"}


class Runner:
    """Runs `footage` commands one after another, without a window, and keeps their output."""

    def __init__(self):
        self.lock, self.thread, self.failed, self.proc = threading.Lock(), None, None, None

    @property
    def log(self):
        return config.HOME / "indexer.log"

    def busy(self):
        return bool(self.thread and self.thread.is_alive())

    def start(self, commands):
        with self.lock:
            if self.busy() or index.is_running():
                raise HTTPException(409, "Indexing is already running")
            self.failed = None
            self.thread = threading.Thread(target=self._run, args=(commands,), daemon=True)
            self.thread.start()

    def _run(self, commands):
        env = {**os.environ, "PYTHONUTF8": "1", "PYTHONUNBUFFERED": "1", "FOOTAGE_HOME": str(config.HOME)}
        for k in ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE"):
            env.pop(k, None)  # each command decides for itself; only `setup` goes online
        for k in [k for k in env if k in ("PYTHONPATH", "PYTHONHOME")]:
            del env[k]
        exe = sys.executable.replace("pythonw.exe", "python.exe")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        with open(self.log, "w", encoding="utf8") as out:
            for c in commands:
                self.proc = subprocess.Popen([exe, "-X", "utf8", "-u", "-m", "footage", *c], stdin=subprocess.DEVNULL, stdout=out,
                                             stderr=subprocess.STDOUT, env=env, creationflags=flags, cwd=Path(__file__).parent.parent)
                if self.proc.wait() and "--gpu" not in c:  # without the graphics card, it's only slower
                    self.failed = "Downloading failed" if c[0] == "setup" else "Indexing stopped because of a problem"
                    return

    def kill(self):
        """Stop at once. Finished files are already saved, so nothing is lost."""
        if self.busy() and self.proc:
            self.proc.kill()

    def lines(self, n=60):
        try:
            text = self.log.read_text("utf8", errors="replace")[-20000:]
        except OSError:
            return []
        out = [l.rsplit("\r", 1)[-1].rstrip()[:300] for l in text.replace("\r\n", "\n").split("\n")]
        skip = ("token_id", "Warning", "warnings.warn", "[ WARN", "Loading weights")
        return [l for l in out if l.strip() and not any(s in l for s in skip)][-n:]


def local_only(request: Request):
    """Setup can browse folders, so it works only on the computer that runs the app."""
    if not request.client or request.client.host not in ("127.0.0.1", "::1"):
        raise HTTPException(403, "Open Setup on the computer that runs the app")


def router(con, write, picker=None, find=None):
    api = APIRouter(prefix="/api/setup", dependencies=[Depends(local_only)])
    runner = api.runner = Runner()

    def missing(cfg):
        """Models that `footage setup` hasn't downloaded yet."""
        have = db.get_state(con, "downloaded") or [db.get_state(con, "siglip"), config.DEFAULTS["whisper"]]
        return [m for m in (cfg["siglip"], cfg["whisper"]) if m and m not in have]

    @api.get("")
    def state():
        cfg = config.load()
        running = runner.busy() or index.is_running()
        roots = [{"path": r, "items": con.execute("SELECT COUNT(*) FROM media WHERE missing=0 AND substr(path,1,?)=?",
                                                  (len(index.inside(r)), index.inside(r))).fetchone()[0],
                  "found": os.path.isdir(r), "scan": db.get_state(con, "scan:" + r)} for r in db.get_state(con, "roots", [])]
        n = dict(con.execute("""SELECT COUNT(*) total, COALESCE(SUM(kind='photo'),0) photos, COALESCE(SUM(kind='video'),0) videos,
            COALESCE(SUM(error IS NULL AND NOT (scrub AND tag AND meaning AND faces)),0) waiting,
            COALESCE(SUM(caption IS NOT NULL),0) described FROM media WHERE missing=0""").fetchone())
        n["undescribed"] = con.execute("SELECT COUNT(*) FROM media WHERE missing=0 AND error IS NULL AND scrub=1 AND story=0"
                                       + ("" if cfg["story_photos"] else " AND kind='video'")).fetchone()[0]
        used = db.get_state(con, "siglip")
        return {
            "folders": roots, "counts": n, "running": running, "failed": runner.failed,
            "pausing": running and bool(db.get_state(con, "stop")),
            "progress": db.get_state(con, "progress") if running else None, "log": runner.lines(),
            "errors": [dict(r) for r in con.execute("SELECT path, error FROM media WHERE error IS NOT NULL AND missing=0 LIMIT 200")],
            "settings": {
                "search": next((k for k, v in SEARCH.items() if v == cfg["siglip"]), "custom"),
                "speech": next((k for k, v in SPEECH.items() if v == cfg["whisper"]), "custom"),
                "describe": "off" if not cfg["story"] else "all" if cfg["story_photos"] else "videos",
                "story_model": cfg["story_model"]},
            "hide_unreal": bool(db.get_state(con, "hide_unreal")),
            "unreal": con.execute(f"SELECT COUNT(*) FROM media m WHERE missing=0 AND {db.UNREAL}").fetchone()[0],
            "rebuild": bool(used and used != cfg["siglip"]), "download": missing(cfg), "index_folder": str(config.HOME)}

    @api.get("/computer")
    def computer():
        """Slower checks, so the page asks for these only once."""
        found = None
        try:
            import torch
            if torch.cuda.is_available():
                found = torch.cuda.get_device_name(0)
            elif torch.backends.mps.is_available():
                found = "Apple graphics"
        except Exception:
            pass
        s = models.Story(config.load())
        names = s.installed()
        return {"gpu": found or ((gpu.folder() / "ready").exists() and gpu.card()) or None, "ollama": names is not None, "models": names or [], "problem": s.problem()}

    @api.post("/pick")
    def pick():
        """The computer's own folder dialog, when the desktop app provides one."""
        try:
            return {"path": picker() if picker else None}
        except Exception as e:  # the page then shows its own folder list
            print(f"No folder dialog: {type(e).__name__}: {e}")
            return {"path": None}

    @api.get("/browse")
    def browse(path: str = ""):
        if not path:
            home = Path.home()
            places = [home] + [home / n for n in ("Pictures", "Videos", "Movies", "OneDrive/Pictures", "Downloads")]
            if os.name == "nt":
                places += [Path(f"{d}:\\") for d in string.ascii_uppercase if os.path.exists(f"{d}:\\")]
            else:
                places += [Path(p) for p in ("/mnt", "/media", "/Volumes", "/")]
            return {"path": "", "parent": None, "folders": [{"name": str(p), "path": str(p)} for p in places if p.is_dir()]}
        p = Path(path)
        if not p.is_absolute() or not p.is_dir():
            raise HTTPException(400, "That folder doesn't exist")
        try:
            subs = sorted((e for e in os.scandir(p) if not e.name.startswith((".", "$")) and _is_dir(e)), key=lambda e: e.name.lower())
        except OSError:
            raise HTTPException(400, "Windows or your account doesn't allow access to that folder")
        return {"path": str(p), "parent": str(p.parent) if p.parent != p else "",
                "folders": [{"name": e.name, "path": e.path} for e in subs[:2000]]}

    @api.post("/folders")
    def add(body: dict = Body(...)):
        raw = str(body.get("path") or "").strip().strip('"')
        if not os.path.isabs(raw) or not os.path.isdir(raw):
            raise HTTPException(400, "That folder doesn't exist. Enter its full path")
        path = os.path.realpath(raw)
        if index.inside(path).startswith(index.inside(os.path.realpath(config.HOME))):
            raise HTTPException(400, "That's where the app keeps its own files")
        with write:
            roots = db.get_state(con, "roots", [])
            for r in roots:
                if index.inside(path).startswith(index.inside(r)):
                    raise HTTPException(400, "That folder is already included")
            roots = [r for r in roots if not index.inside(r).startswith(index.inside(path))]
            db.set_state(con, "roots", sorted(roots + [path]))
            con.commit()
        return state()

    @api.post("/folders/remove")
    def remove(body: dict = Body(...)):
        if runner.busy() or index.is_running():
            raise HTTPException(409, "Pause indexing first")
        path = str(body.get("path"))
        with write:
            roots = db.get_state(con, "roots", [])
            if path not in roots:
                raise HTTPException(404, "That folder isn't in the list")
            pre = index.inside(path)
            ids = [r[0] for r in con.execute("SELECT id FROM media WHERE substr(path,1,?)=?", (len(pre), pre))]
            for i in ids:
                con.execute("DELETE FROM words WHERE rowid=?", (i,))
                con.execute("DELETE FROM media WHERE id=?", (i,))
            con.execute("DELETE FROM people WHERE id NOT IN (SELECT person_id FROM facelist WHERE person_id IS NOT NULL)")
            db.set_state(con, "roots", [r for r in roots if r != path])
            con.execute("DELETE FROM state WHERE key=?", ("scan:" + path,))
            db.bump(con, "vec_reset")
            con.commit()
        for i in ids:
            shutil.rmtree(index._thumb_dir(i), ignore_errors=True)
        return state()

    @api.post("/settings")
    def settings(body: dict = Body(...)):
        if runner.busy() or index.is_running():
            raise HTTPException(409, "Pause indexing before you change settings")
        new = {}
        if body.get("search") in SEARCH:
            new["siglip"] = SEARCH[body["search"]]
        if body.get("speech") in SPEECH:
            new["whisper"] = SPEECH[body["speech"]]
        if body.get("describe") in ("off", "videos", "all"):
            new["story"] = body["describe"] != "off"
            new["story_photos"] = body["describe"] == "all"
        if model := str(body.get("story_model") or "").strip():
            new["story_model"] = model
        try:
            config.save(new)
        except SystemExit as e:
            raise HTTPException(400, str(e))
        return state()

    @api.post("/hide-unreal")
    def hide_unreal(body: dict = Body(...)):
        """Takes effect at once, and uses what the index already knows."""
        on = bool(body.get("on"))
        if on and not index.is_running():  # otherwise, the indexer does this when it finishes
            with write:
                unreal.update(con, lambda: unreal.Judge(find.embed_all))
        with write:
            db.set_state(con, "hide_unreal", on)
            con.commit()
        return state()

    @api.post("/start")
    def start(body: dict = Body(default={})):
        if not db.get_state(con, "roots", []):
            raise HTTPException(400, "Add a folder first")
        cfg = config.load()
        with write:
            db.set_state(con, "stop", False)
            db.set_state(con, "progress", None)
            con.commit()
        runner.start(([["setup", "--gpu"]] if gpu.wanted() else []) + ([["setup"]] if missing(cfg) else []) + [["index"] + (["--retry"] if body.get("retry") else [])])
        return state()

    @api.post("/pause")
    def pause():
        with write:
            db.set_state(con, "stop", True)
            con.commit()
        return state()

    @api.post("/get-story-model")
    def get_story_model():
        runner.start([["setup", "--captions"]])
        return state()

    return api


def _is_dir(e):
    try:
        return e.is_dir()
    except OSError:
        return False
