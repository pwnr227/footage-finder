"""Reading photos and videos: metadata, single frames, and adaptive scrubbing.

Library files are only ever opened for reading.
"""
import io
import os
import re
from datetime import datetime
from zoneinfo import ZoneInfo

import av
import numpy as np
from PIL import Image, ImageOps
from pillow_heif import register_heif_opener

from . import dates
from .dates import wall

register_heif_opener()
av.logging.set_level(av.logging.PANIC)

PHOTO = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif", ".tif", ".tiff", ".gif", ".bmp", ".avif"}
VIDEO = {".mp4", ".mov", ".m4v", ".mkv", ".avi", ".mts", ".m2ts", ".webm", ".mpg", ".mpeg", ".3gp", ".wmv", ".insv", ".lrv"}
SKIP_DIRS = {"@eadir", "#recycle", "#snapshot", "$recycle.bin", "lost+found", "node_modules"}
THUMB = 512


def online_only(st):
    """True for iCloud or OneDrive files that aren't on this computer. Reading one waits for a download, maybe forever."""
    return bool(getattr(st, "st_file_attributes", 0) & (0x1000 | 0x40000 | 0x400000))  # offline, recall on open, recall on read


def walk(root, report=None):
    """Yield (path, kind). Notes in `report` what was seen, to explain a folder that looks empty."""
    report = {} if report is None else report
    report.update(files=0, other={}, errors=[])
    for d, dirs, files in os.walk(root, onerror=lambda e: report["errors"].append(str(e)[:200])):
        report["files"] += len(files)
        dirs[:] = sorted(x for x in dirs if not x.startswith(".") and x.lower() not in SKIP_DIRS)
        for f in sorted(files):
            ext = os.path.splitext(f)[1].lower()
            kind = "photo" if ext in PHOTO else "video" if ext in VIDEO else None
            if kind and not f.startswith("."):
                yield os.path.join(d, f), kind
            elif not kind:
                report["other"][ext or "no extension"] = report["other"].get(ext or "no extension", 0) + 1


# --- Metadata ----------------------------------------------------------------
# Times are stored as "local wall clock, encoded as if it were UTC", because most
# cameras record local time without a zone. Same-day matching needs local days.

def _sane(ts):
    return ts if ts and wall(datetime(1990, 1, 1)) < ts < wall(datetime.now()) + 2 * 86400 else None


def _finish(meta, path, tz, inside=None):
    name = os.path.basename(path)
    meta["file_date"] = wall(datetime.fromtimestamp(dates.of_file(os.stat(path)), tz).replace(tzinfo=None))
    if not meta.get("taken"):
        for src, t in (("sidecar", dates.sidecar(path)), ("name", dates.from_name(name)), ("embedded", inside)):
            if t:
                meta["taken"], meta["taken_src"] = t, src
                break
        else:  # dates.update() decides whether this is believable
            meta["taken"], meta["taken_src"] = meta["file_date"], "mtime"
    meta["screenshot"] = int(bool(meta.get("screenshot") or re.search(r"screen.?(shot|cast|rec)|capture d.écran", name, re.I)))
    return meta


def photo_meta(im: Image.Image, path, tz):
    ex = im.getexif()
    sub, gps = ex.get_ifd(0x8769), ex.get_ifd(0x8825)
    meta = {"width": im.width, "height": im.height}
    if ex.get(0x0112, 1) in (5, 6, 7, 8):
        meta["width"], meta["height"] = im.height, im.width
    raw = sub.get(0x9003) or sub.get(0x9004)
    if raw:
        try:
            meta["clock"] = wall(datetime.strptime(str(raw).strip("\0 ")[:19], "%Y:%m:%d %H:%M:%S"))
            meta["taken"] = _sane(meta["clock"])
            meta["taken_src"] = "camera"
        except ValueError:
            pass
    make, model = (str(ex.get(k, "")).strip("\0 ") for k in (0x010F, 0x0110))
    meta["camera"] = (model if model.lower().startswith(make.lower()) else f"{make} {model}").strip() or None
    try:
        lat, lon = (float(v[0]) + float(v[1]) / 60 + float(v[2]) / 3600 for v in (gps[2], gps[4]))
        lat, lon = (-lat if gps.get(1) == "S" else lat), (-lon if gps.get(3) == "W" else lon)
        if (abs(lat) > 1e-6 or abs(lon) > 1e-6) and abs(lat) <= 90 and abs(lon) <= 180:
            meta["lat"], meta["lon"] = lat, lon
    except (KeyError, ValueError, TypeError, ZeroDivisionError, IndexError):
        pass
    comment = sub.get(0x9286, b"")
    meta["screenshot"] = b"Screenshot" in (comment if isinstance(comment, bytes) else str(comment).encode())
    return _finish(meta, path, tz, dates.embedded(im.info, ex))


def _open(path):
    try:
        return av.open(path, metadata_errors="ignore")
    except TypeError:  # newer PyAV dropped the option
        return av.open(path)


def _rotation(frame):
    try:
        return int(round(frame.rotation)) % 360
    except AttributeError:
        return 0


def _image(frame, size=None, sar=None):
    """Convert a decoded frame to an upright PIL image, scaling first because it is cheaper."""
    w, h = frame.width, frame.height
    dw = w * float(sar) if sar else w
    k = min(1, size / max(dw, h)) if size else 1
    im = frame.reformat(width=max(2, round(dw * k)), height=max(2, round(h * k)), format="rgb24").to_image()
    rot = _rotation(frame)
    return im.rotate(rot, expand=True) if rot else im


def video_meta(c, path, tz):
    st = c.streams.video[0]
    tags = {k.lower(): v for k, v in {**st.metadata, **c.metadata}.items()}
    dur = c.duration / 1e6 if c.duration else float(st.duration * st.time_base) if st.duration else 0
    meta = {"width": st.width, "height": st.height, "duration": dur}
    local, utc = tags.get("com.apple.quicktime.creationdate"), tags.get("creation_time")
    try:
        if local:
            meta["clock"] = wall(datetime.fromisoformat(local).replace(tzinfo=None))
        elif utc:
            meta["clock"] = wall(datetime.fromisoformat(utc.replace("Z", "+00:00")).astimezone(tz).replace(tzinfo=None))
        meta["taken"], meta["taken_src"] = _sane(meta.get("clock")), "camera"
    except ValueError:
        pass
    make = tags.get("com.apple.quicktime.make", "")
    model = tags.get("com.apple.quicktime.model") or tags.get("com.android.model") or ""
    meta["camera"] = f"{make} {model}".strip() or None
    loc = tags.get("com.apple.quicktime.location.iso6709") or tags.get("location") or ""
    m = re.match(r"([+-]\d+(?:\.\d+)?)([+-]\d+(?:\.\d+)?)", loc)
    if m and (float(m[1]) or float(m[2])) and abs(float(m[1])) <= 90 and abs(float(m[2])) <= 180:
        meta["lat"], meta["lon"] = float(m[1]), float(m[2])
    return _finish(meta, path, tz)


# --- Frames ------------------------------------------------------------------

class Video:
    """Random access to frames. Seeks instead of reading the whole file, so it is kind to a NAS."""

    def __init__(self, path):
        self.c = _open(path)
        if not self.c.streams.video:
            self.c.close()
            raise ValueError("no video stream")
        self.st = self.c.streams.video[0]
        self.st.thread_type = "AUTO"
        self.start = float((self.st.start_time or 0) * self.st.time_base)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.c.close()

    def image(self, frame, size=None):
        return _image(frame, size, self.st.sample_aspect_ratio)

    def at(self, t, slack=0.0):
        """Return (time, frame) for the first frame at or after t - slack."""
        target = t + self.start
        self.c.seek(int(target / self.st.time_base), stream=self.st, backward=True)
        last = None
        for f in self.c.decode(self.st):
            if f.time is None:
                continue
            last = f
            if f.time >= target - slack - 1e-3:
                break
        return (max(0.0, last.time - self.start), last) if last else None


def read_meta(path, kind, tz):
    if kind == "photo":
        with Image.open(path) as im:
            return photo_meta(im, path, tz)
    with Video(path) as v:
        return video_meta(v.c, path, tz)


def frame_at(path, kind, t=0.0, size=None) -> Image.Image:
    """One frame at full quality, or scaled so that its long edge is `size`."""
    if kind == "photo":
        with Image.open(path) as im:
            im = ImageOps.exif_transpose(im).convert("RGB")
    else:
        with Video(path) as v:
            r = v.at(t)
            if not r:
                raise ValueError("no frame at that time")
            return v.image(r[1], size)
    if size:
        im.thumbnail((size, size), Image.LANCZOS)
    return im


def _signature(im):
    return np.asarray(im.convert("L").resize((32, 18), Image.BILINEAR), np.float32)


def scrub_times(duration, look, min_step, max_step, max_frames, moving=14.0, changed=8.0, glance=2.0):
    """Walk through a video like a person scrubbing.

    Glances at least every `glance` seconds, and more often in action. Keeps a frame when the picture
    has changed, or when `max_step` seconds have passed, so static shots store few frames and short
    shots aren't missed. look(t, slack) returns (actual_time, signature, payload) or None.
    Yields (time, payload).
    """
    floor = max(min_step, duration / max_frames)
    glance = max(glance, floor)
    t, step, kept, n, last_t, prev = 0.0, floor, None, 0, -1.0, None
    while n < max_frames and (t < duration - 0.05 or n == 0):
        got = look(t, step / 3 if n else 0)
        if got is None:
            if n == 0:
                return
            t += step
            continue
        at, sig, payload = got
        if at > last_t + 1e-3:
            if kept is None or at - kept[0] >= max_step - 0.05 or float(np.abs(sig - kept[1]).mean()) >= changed:
                yield at, payload
                n, kept = n + 1, (at, sig)
            step = floor if prev is None or float(np.abs(sig - prev).mean()) > moving else glance
            last_t, prev = at, sig
        t = max(t, at) + step


def _jpeg(im, q=82):
    b = io.BytesIO()
    im.save(b, "JPEG", quality=q)
    return b.getvalue()


def scrub(path, kind, cfg):
    """Return (metadata, [(time, jpeg_bytes)])."""
    tz = ZoneInfo(cfg["timezone"]) if cfg["timezone"] else None
    if kind == "photo":
        with Image.open(path) as im:
            meta = photo_meta(im, path, tz)
            im.draft("RGB", (THUMB * 2, THUMB * 2))
            im = ImageOps.exif_transpose(im)
            if im.mode in ("RGBA", "LA", "P"):
                im = im.convert("RGBA")
                bg = Image.new("RGB", im.size, "white")
                bg.paste(im, mask=im.getchannel("A"))
                im = bg
            im = im.convert("RGB")
        im.thumbnail((THUMB, THUMB), Image.LANCZOS)
        return meta, [(0.0, _jpeg(im))]
    with Video(path) as v:
        meta = video_meta(v.c, path, tz)

        def look(t, slack):
            r = v.at(t, slack)
            if not r:
                return None
            im = v.image(r[1], THUMB)
            if _rotation(r[1]) in (90, 270):
                meta["width"], meta["height"] = v.st.height, v.st.width
            return r[0], _signature(im), im

        frames = [(t, _jpeg(im)) for t, im in
                  scrub_times(meta["duration"], look, cfg["min_step"], cfg["max_step"], cfg["max_frames"])]
    if not frames:
        raise ValueError("no frames could be decoded")
    return meta, frames


def audio(path, limit=4 * 3600):
    """Mono 16 kHz float audio, or None when there is no audio track."""
    with _open(path) as c:
        if not c.streams.audio:
            return None
        r = av.AudioResampler("s16", "mono", 16000)
        out, n = [], 0
        try:
            for f in c.decode(audio=0):
                for o in r.resample(f):
                    a = o.to_ndarray().ravel()
                    out.append(a)
                    n += len(a)
                if n > limit * 16000:
                    break
        except av.error.FFmpegError:
            pass  # keep what decoded before the damaged part
    return np.concatenate(out).astype(np.float32) / 32768 if out else None


def make_proxy(path, dest, height=720):
    """Write an H.264 copy for browsers that cannot play the original codec."""
    tmp = str(dest) + ".part"
    with Video(path) as v:  # both output streams must exist before the first packet is written
        w, h = (n // 2 * 2 for n in v.image(v.at(0)[1], height * 16 // 9).size)
    with _open(path) as src, av.open(tmp, "w", format="mp4", options={"movflags": "faststart"}) as out:
        vin = src.streams.video[0]
        vin.thread_type = "AUTO"
        ain = src.streams.audio[0] if src.streams.audio else None
        aout = None
        vout = out.add_stream("libx264", rate=vin.average_rate or 30, options={"crf": "24", "preset": "veryfast"})
        vout.width, vout.height, vout.pix_fmt = w, h, "yuv420p"
        vout.codec_context.time_base = vin.time_base
        if ain:
            aout = out.add_stream("aac", rate=48000)
            rs = av.AudioResampler("fltp", "stereo", 48000)
        for f in src.decode(*[s for s in (vin, ain) if s]):
            if isinstance(f, av.VideoFrame):
                im = _image(f, height * 16 // 9, vin.sample_aspect_ratio)
                im = im.crop((0, 0, w, h))
                g = av.VideoFrame.from_image(im)
                g.pts, g.time_base = f.pts, vin.time_base
                out.mux(vout.encode(g))
            elif aout:
                for g in rs.resample(f):
                    out.mux(aout.encode(g))
        for s in filter(None, (vout, aout)):
            out.mux(s.encode(None))
    os.replace(tmp, dest)
