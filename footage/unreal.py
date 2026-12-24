"""Spots pictures that aren't of real life: screenshots, memes, drawings, and graphics.

It compares each picture's stored vector with short descriptions, so nothing is analyzed again.
Pictures with camera or GPS details are never judged by looks, because a camera took them.
"""
import numpy as np

REAL = ["a photo of a person", "a selfie", "a photo of friends or family", "a photo of a landscape", "a photo of food",
        "a photo of a pet", "a photo of a room", "a photo of a building or street", "a black and white photograph",
        "an old family photograph", "a photo of an object on a table", "a photo of a sign", "a photo of a whiteboard or paper",
        "a blurry photo taken with a phone", "a photo taken outdoors", "a photo of a vehicle"]
UNREAL = {
    "meme": ["a meme with text", "a funny internet meme with a caption",
             "a picture with large white caption text at the top and bottom", "a reaction image with text above it"],
    "screenshot": ["a screenshot of a phone", "a screenshot of a website", "a screenshot of an app",
                   "a screenshot of a text message conversation", "a screenshot of a video game",
                   "a screenshot of a social media post"],
    "drawing": ["a cartoon", "a comic strip", "a digital illustration", "clip art", "an anime drawing", "a computer generated image"],
    "graphic": ["a logo", "an infographic", "a poster with text", "a chart or diagram", "a quote on a plain background"],
}
MARGIN = 0.012  # how much closer to an unreal description a picture must be; higher hides less


class Judge:
    def __init__(self, texts):
        """texts: a function that turns a list of descriptions into vectors."""
        self.real = texts(REAL)
        self.unreal = {k: texts(v) for k, v in UNREAL.items()}

    def label(self, vec):
        score = {k: float((v @ vec).max()) for k, v in self.unreal.items()}
        best = max(score, key=score.get)
        return best if score[best] - float((self.real @ vec).max()) > MARGIN else None


def update(con, get_judge):
    """Judge items that haven't been judged. get_judge is called only if a picture needs a look."""
    judge = None
    rows = con.execute("""SELECT id, kind, screenshot, camera, loc_src FROM media
                          WHERE judged=0 AND meaning=1 AND missing=0""").fetchall()
    out = []
    for m in rows:
        label = None
        if m["screenshot"]:
            label = "screenshot"
        elif m["kind"] == "photo" and not m["camera"] and m["loc_src"] != "gps":
            r = con.execute("SELECT emb FROM frames WHERE media_id=? AND emb IS NOT NULL", (m["id"],)).fetchone()
            if r:
                judge = judge or get_judge()
                label = judge.label(np.frombuffer(r[0], np.float16).astype(np.float32))
        out.append((label, m["id"]))
    con.executemany("UPDATE media SET unreal=?, judged=1 WHERE id=?", out)
    con.commit()
    return len(out)
