import argparse
import os
import sys


def main():
    p = argparse.ArgumentParser(prog="footage", description="Local AI search for a large photo and video library.")
    sub = p.add_subparsers(dest="cmd", required=True)
    from .index import STEPS
    i = sub.add_parser("index", help="index folders, or continue where the last run stopped")
    i.add_argument("folders", nargs="*", help="folders to add; empty means the folders from earlier runs")
    i.add_argument("--steps", default=",".join(STEPS), help="comma-separated subset of: %(default)s")
    i.add_argument("--redo", default="", help="steps to run again for everything")
    i.add_argument("--limit", type=int, help="stop after this many files")
    i.add_argument("--retry", action="store_true", help="try files that failed before")
    s = sub.add_parser("serve", help="run the web app")
    s.add_argument("--host", default="127.0.0.1", help="0.0.0.0 to allow other devices (needs FOOTAGE_PASSWORD)")
    s.add_argument("--port", type=int, default=8420)
    sub.add_parser("app", help="open the app in its own window")
    sub.add_parser("mcp", help="run the MCP server on stdio")
    sub.add_parser("status", help="show index progress and unreadable files")
    u = sub.add_parser("setup", help="download the models and place names once, so that everything else works offline")
    u.add_argument("--gpu", action="store_true", help="desktop app only: download NVIDIA support")
    u.add_argument("--keep", action="store_true", help=argparse.SUPPRESS)
    u.add_argument("--captions", action="store_true", help="only ask Ollama to download the caption model")
    a = p.parse_args()

    from . import config, gpu
    gpu.use()
    if os.environ.get("FOOTAGE_APP") and "HF_HOME" not in os.environ:
        # Keep models with the app's other files, unless an earlier version already downloaded them.
        if not os.path.isdir(os.path.expanduser("~/.cache/huggingface/hub/models--google--siglip2-base-patch16-224")):
            os.environ["HF_HOME"] = str(config.HOME / "huggingface")
    cfg = config.load()
    if a.cmd == "setup":
        config.SETUP = True
    elif cfg["offline"]:
        config.lock_down()

    if a.cmd == "index":
        from . import db, index
        steps, redo = a.steps.split(","), [x for x in a.redo.split(",") if x]
        bad = set(steps + redo) - set(STEPS)
        if bad:
            sys.exit(f"Unknown steps: {', '.join(bad)}")
        folders = a.folders or db.get_state(db.connect(), "roots", [])
        if not folders:
            sys.exit("Give at least one folder, for example: footage index /mnt/nas/photos")
        try:
            index.run(folders, steps, redo, a.limit, a.retry)
        except KeyboardInterrupt:
            print("\nStopped. Run `footage index` to continue.")
            os._exit(130)
    elif a.cmd == "serve":
        password = os.environ.get("FOOTAGE_PASSWORD")
        if a.host not in ("127.0.0.1", "localhost", "::1") and not password:
            sys.exit("Set FOOTAGE_PASSWORD before you open the app to other devices.")
        import threading

        import uvicorn

        from .server import create_app
        app = create_app(password)
        # Load the search model now, so that the first search is quick.
        threading.Thread(target=app.state.warm_up, daemon=True).start()
        threading.Thread(target=app.state.check_for_new, daemon=True).start()
        print(f"Open http://{'localhost' if a.host in ('127.0.0.1', '0.0.0.0') else a.host}:{a.port}")
        uvicorn.run(app, host=a.host, port=a.port, log_level="warning")
    elif a.cmd == "setup":
        from . import db, models, places
        if a.gpu:
            sys.exit(0 if gpu.install(a.keep) else 1)
        if a.captions:
            models.Story(cfg).pull()
            return
        for what, get in (("search model", lambda: models.Siglip(cfg["siglip"])), ("audio models", lambda: models.Ears(cfg)),
                          ("face models", models.Faces), ("place names", places.Gazetteer)):
            print(f"Getting the {what}...", flush=True)
            get()
        con = db.connect()
        have = db.get_state(con, "downloaded") or [db.get_state(con, "siglip")]
        db.set_state(con, "downloaded", sorted({x for x in [*have, cfg["siglip"], cfg["whisper"]] if x}))
        con.commit()
        print("Done. Everything except the optional Ollama model is on this computer.")
    elif a.cmd == "app":
        from .desktop import main as run
        run()
    elif a.cmd == "mcp":
        if not cfg["allow_mcp"]:
            sys.exit("AI app access is off. With a cloud model such as Claude, it would send frames off this computer. "
                     "To allow it anyway, set allow_mcp = true in config.toml.")
        from .mcp_server import main as run
        run()
    else:
        from . import db
        con = db.connect()
        r = con.execute("""SELECT COUNT(*) n, SUM(scrub) a, SUM(tag) b, SUM(meaning) c, SUM(kind='video' AND story) d,
                           SUM(kind='video') v, SUM(faces) e FROM media WHERE missing=0""").fetchone()
        print(f"{r['n']} items. Scrub {r['a']}, tag {r['b']}, meaning {r['c']}, faces {r['e']}, story {r['d']} of {r['v']} videos.")
        for e in con.execute("SELECT path, error FROM media WHERE error IS NOT NULL AND missing=0 LIMIT 200"):
            print(f"  {e['path']}: {e['error']}")


if __name__ == "__main__":
    main()
