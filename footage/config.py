"""Settings. Defaults live here; override them in $FOOTAGE_HOME/config.toml."""
import json
import os
import re
import tomllib
from pathlib import Path
from urllib.parse import urlsplit

SETUP = False

HOME = Path(os.environ.get("FOOTAGE_HOME", "~/.local/share/footage-finder")).expanduser()

DEFAULTS = {
    # Local-only mode. Blocks downloads, online maps, and story models on other computers.
    # `footage setup` is the only command that goes online while this is on.
    "offline": True,
    # Lets an AI app search the library through `footage mcp`. If that app uses a cloud model,
    # such as Claude, the frames and details it looks at LEAVE this computer.
    "allow_mcp": False,
    # Used only for videos that record UTC time with no local offset.
    "timezone": "",  # for example "America/Los_Angeles"; empty means the system zone
    # Scrub: seconds between frames when there is action / when nothing happens.
    "min_step": 1.0,
    "max_step": 10.0,
    "max_frames": 400,
    "decode_workers": 2,
    # Meaning. "google/siglip2-so400m-patch14-384" is the 1,152-number model from the
    # video: better, but about 10x slower. Changing this needs `footage index --redo meaning`.
    "siglip": "google/siglip2-base-patch16-224",
    # Tag: audio.
    "whisper": "base",  # "" turns transcription off
    "whisper_device": "cpu",  # "cuda" is faster, but needs the CUDA 12 and cuDNN 9 libraries
    "sounds": "MIT/ast-finetuned-audioset-10-10-0.4593",  # "" turns sound tags off
    # Story: any Ollama server, on this computer or another one. Use an "-instruct" model:
    # the plain qwen3-vl tags think at length and run out of room before they answer.
    "ollama_url": "http://localhost:11434",
    "story_model": "qwen3-vl:4b-instruct",
    "story": True,
    "story_photos": False,
    # Faces.
    "face_match": 0.45,
}


def load() -> dict:
    cfg = dict(DEFAULTS)
    f = HOME / "config.toml"
    if f.exists():
        user = tomllib.loads(f.read_text("utf8"))
        unknown = set(user) - set(DEFAULTS)
        if unknown:
            raise SystemExit(f"Unknown settings in {f}: {', '.join(sorted(unknown))}")
        cfg.update(user)
    if cfg["offline"]:
        host = urlsplit(cfg["ollama_url"]).hostname
        if host not in ("localhost", "127.0.0.1", "::1"):
            raise SystemExit(f"offline is on, but ollama_url points to another computer ({host}).")
        if re.search(r"[:-]cloud$", cfg["story_model"]):
            raise SystemExit("offline is on, but story_model is an Ollama cloud model.")
    return cfg


def save(new: dict):
    """Change settings in config.toml, keeping the others. Undone if the result isn't allowed."""
    f = HOME / "config.toml"
    before = f.read_text("utf8") if f.exists() else None
    cur = {**(tomllib.loads(before) if before else {}), **new}
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("".join(f"{k} = {json.dumps(v, ensure_ascii=False)}\n" for k, v in cur.items()), "utf8")
    try:
        load()
    except SystemExit:
        f.unlink() if before is None else f.write_text(before, "utf8")
        raise


def lock_down():
    """Stop the model libraries from going online. Call before they are imported."""
    for k in ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE", "HF_HUB_DISABLE_TELEMETRY"):
        os.environ[k] = "1"


def fetch(url, dest):
    """Download a file once. In local-only mode, only `footage setup` may do this."""
    if dest.exists():
        return
    if load()["offline"] and not SETUP:
        raise SystemExit(f"{dest.name} is missing. Run `footage setup` once while you're online.")
    import httpx
    r = httpx.get(url, timeout=300, follow_redirects=True)
    r.raise_for_status()
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(r.content)
