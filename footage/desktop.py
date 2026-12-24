"""The desktop app: a window of its own, with the server and indexer behind it."""
import os
import socket
import sys
import threading
import time
from pathlib import Path

from . import config

TITLE = "Footage Finder"


def _already_open():
    """On Windows, bring an open window to the front instead of starting twice."""
    if os.name != "nt":
        return False
    import ctypes
    k, u = ctypes.windll.kernel32, ctypes.windll.user32
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("FootageFinder")
    _already_open.mutex = k.CreateMutexW(None, False, "FootageFinderApp")
    if k.GetLastError() != 183:
        return False
    u.FindWindowW.restype = ctypes.c_void_p
    h = u.FindWindowW(None, TITLE)
    if h:
        if u.IsIconic(ctypes.c_void_p(h)):  # minimized
            u.ShowWindow(ctypes.c_void_p(h), 9)
        u.SetForegroundWindow(ctypes.c_void_p(h))
    return True


def _port():
    for p in (8420, 0):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", p))
                return s.getsockname()[1]
            except OSError:
                pass


def main():
    config.HOME.mkdir(parents=True, exist_ok=True)
    if _already_open():
        return
    if sys.stdout is None or os.environ.get("FOOTAGE_APP"):  # no console, so keep messages in a file
        sys.stdout = sys.stderr = open(config.HOME / "app.log", "w", encoding="utf8", buffering=1)

    import uvicorn

    from .server import create_app
    picker = {}
    app = create_app(picker=lambda: picker["pick"]() if "pick" in picker else None)
    port = _port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    threading.Thread(target=app.state.warm_up, daemon=True).start()
    threading.Thread(target=app.state.check_for_new, daemon=True).start()
    end = time.time() + 60
    while not server.started and time.time() < end:
        time.sleep(0.05)
    url = f"http://localhost:{port}/"
    try:
        import webview
        webview.settings["ALLOW_DOWNLOADS"] = True
        try:
            small = webview.screens[0].width < 1400 or webview.screens[0].height < 960
        except Exception:
            small = False
        win = webview.create_window(TITLE, url, width=1320, height=880, min_size=(520, 480), text_select=True, maximized=small)

        def pick():
            kind = webview.FileDialog.FOLDER if hasattr(webview, "FileDialog") else webview.FOLDER_DIALOG
            r = win.create_file_dialog(kind)
            return r[0] if r else ""

        def closing():
            if app.state.runner.busy():
                return win.create_confirmation_dialog(
                    TITLE, "Your photos are still being analyzed. Close anyway? You can continue from Setup next time.")

        picker["pick"] = pick
        win.events.closing += closing
        icon = Path(__file__).parent / "static" / "icon.ico"
        webview.start(private_mode=False, storage_path=str(config.HOME / "window"), **({"icon": str(icon)} if os.name != "nt" else {}))
    except Exception as e:  # for example, the Edge WebView2 component is missing
        print(f"No app window ({type(e).__name__}: {e}). Using the browser.")
        picker.clear()
        import webbrowser
        webbrowser.open(url)
        while server.started and not server.should_exit:
            time.sleep(1)
    app.state.runner.kill()
    os._exit(0)
