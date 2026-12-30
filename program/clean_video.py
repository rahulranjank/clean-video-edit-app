"""Clean Video Tool - turns a raw talking video into a clean cut, on your own PC.
Vertical stays vertical and wide stays wide.

    py program\\clean_video.py "my video.MOV"          find takes, then open the editor in your browser
    py program\\clean_video.py "my video.MOV" --auto   make the video at once with the tool's own choice

It never overwrites the raw video, and only cuts the voice (10 ms fade at each cut).
"""
import argparse, json, os, re, shutil, subprocess, sys, tempfile, wave
from pathlib import Path

import takes

# ---------------- SETTINGS: change these if you like ----------------
LANGUAGE = "hi"          # "hi" Hindi/Hinglish, "en" English
MODEL = "deepdml/faster-whisper-large-v3-turbo-ct2"   # slow PC? use "small"
BRIGHTNESS_HDR = 1.00    # starting brightness for iPhone HDR video. 1.00 = brighter, 0.70 = darker
BRIGHTNESS_SDR = 1.00    # starting brightness for normal video
MAX_PAUSE = 0.50         # pauses shorter than this stay, so there are fewer cuts (seconds)
PAD_BEFORE = 0.05        # kept before the first word of a line
PAD_AFTER = 0.08         # kept after the last word of a line
SMOOTH = 0.30            # length of the smooth join. 0 = plain cut
SHORT_SIDE = 1080        # 1080 = Full HD, vertical or wide. The shape follows your video
QUALITY = 17             # lower = better quality and bigger file
# --------------------------------------------------------------------
LOCKED_MODEL = {"deepdml/faster-whisper-large-v3-turbo-ct2": "4df90f75321148c3a29a9e2351b7ddf8f5b115a8"}   # exact copy
FIRST_CUT = 4            # goes up when the automatic choice changes
SPEED = "veryfast"       # "medium" = smaller file, but much slower to save
ZOOM = 0.12              # "small zoom" on a join: how much closer the picture starts. It moves back slowly
LIMITS = {"smooth": (0.0, 0.4), "pause": (0.04, 0.8), "bright": (0.5, 1.5), "colour": (0.5, 1.5)}
CLASH = 22               # colour difference above which two places are never faded into each other
SOLID = 9                # smallest solid shape that counts, in 1/8 pixels
LIKELY = 20              # difficult joins: how many of the most likely matches get the full, slow check
MAX_CLASH = 0.30         # if more of the picture than this clashes, use a plain cut
MAX_FACE = 0.02          # the same for the upper part, where the face is
WIDTH, HEIGHT = 1080, 1920   # set from the video in main()
JOIN_LIMITS = {"zoom": (0.03, 0.25), "smooth": (0.05, 0.4), "pause": (0.04, 0.8)}   # settings of a single join
PROGRAM = Path(__file__).resolve().parent      # the code
TOOL = PROGRAM.parent                          # the main folder, with your videos
DEFAULTS = {"smooth": SMOOTH, "pause": PAD_AFTER, "match": True, "bright": 1.0, "colour": 1.0}


def find_ffmpeg():
    found = shutil.which("ffmpeg")
    if found:
        return found
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


def probe(ff, video):
    text = subprocess.run([ff, "-hide_banner", "-i", str(video)], capture_output=True,
                          text=True, encoding="utf-8", errors="replace").stderr
    stream = next((l for l in text.splitlines() if "Video:" in l and "attached pic" not in l), None)
    if not stream or "Audio:" not in text:
        sys.exit("This file needs both a picture and a sound track. Is it the right video?")
    m = re.search(r"([\d.]+) fps", stream)
    fps = float(m.group(1)) if m else 30.0
    std = [(24000, 1001), (24, 1), (25, 1), (30000, 1001), (30, 1), (50, 1), (60000, 1001), (60, 1)]
    num, den = min(std, key=lambda r: abs(r[0] / r[1] - fps))
    if abs(num / den - fps) > 0.5:
        num, den = 30, 1
    h, mnt, s = re.search(r"Duration: (\d+):(\d+):([\d.]+)", text).groups()
    hdr = "hlg" if "arib-std-b67" in stream else "pq" if "smpte2084" in stream else None
    return num, den, int(h) * 3600 + int(mnt) * 60 + float(s), hdr


def output_size(ff, video):
    """Shape of the picture as you see it (after phone rotation), with the short side at SHORT_SIDE."""
    text = subprocess.run([ff, "-hide_banner", "-i", str(video), "-map", "0:v:0", "-vf", "scale=iw*sar:ih,setsar=1",
                           "-frames:v", "1", "-f", "null", "-"], capture_output=True,
                          text=True, encoding="utf-8", errors="replace").stderr
    m = re.search(r"Video:.*?\b(\d{2,5})x(\d{2,5})\b", text[text.find("Output #0"):])
    if "Output #0" not in text or not m:
        sys.exit("Could not read the size of the picture.")
    w, h = int(m.group(1)), int(m.group(2))
    k = SHORT_SIDE / min(w, h)
    w, h = 2 * round(w * k / 2), 2 * round(h * k / 2)
    full = round(SHORT_SIDE * 16 / 9)                # a few pixels off 16:9 or 9:16 becomes exact
    return (full if abs(w - full) < 9 else w), (full if abs(h - full) < 9 else h)


def load_audio(ff, video, tmp):
    import numpy as np
    wav = Path(tmp) / "voice.wav"
    subprocess.run([ff, "-y", "-v", "error", "-i", str(video), "-map", "0:a:0", "-vn", "-af",
                    "aresample=async=1:first_pts=0", "-ar", "48000", "-c:a", "pcm_s16le", str(wav)], check=True)
    with wave.open(str(wav)) as w:
        ch = w.getnchannels()
        data = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).reshape(-1, ch)
    return wav, data


# ---------- step 1: words ----------
def transcribe(ff, wav, duration, say=lambda step, part=0.0: None):
    """Hear every spoken piece on its own. Heard together, repeated takes get lost."""
    os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
    import numpy as np
    import faster_whisper.transcribe as inside
    from faster_whisper import WhisperModel
    from faster_whisper.vad import VadOptions, get_speech_timestamps
    # Give the model the sound itself, not a file: its own file reader breaks with newer "av" versions.
    raw = subprocess.run([ff, "-v", "error", "-i", str(wav), "-ac", "1", "-ar", "16000", "-f", "f32le", "-"],
                         stdout=subprocess.PIPE, check=True).stdout
    sound = np.frombuffer(raw, dtype=np.float32).copy()
    spoken = get_speech_timestamps(sound, VadOptions(threshold=0.35, min_silence_duration_ms=450, speech_pad_ms=120,
                                                     min_speech_duration_ms=150, max_speech_duration_s=27))
    say("model")
    print("Loading the speech model (the first time it downloads about 1.6 GB)...")
    model = WhisperModel(MODEL, revision=LOCKED_MODEL.get(MODEL), device="cpu", compute_type="int8",
                         cpu_threads=min(8, max(4, (os.cpu_count() or 4) // 2)))
    window, pad_or_trim = [3000], getattr(inside, "pad_or_trim", None)
    if pad_or_trim:                                 # short pieces need only half of the model's 30 seconds
        inside.pad_or_trim = lambda x, length=3000, **k: pad_or_trim(x, min(length, window[0]), **k)

    def hear(a, b, size):
        window[0], seconds, quiet = size, (b - a) / 16000, np.zeros(3200, np.float32)
        found, _ = model.transcribe(np.concatenate([quiet, sound[a:b], quiet]), language=LANGUAGE, word_timestamps=True,
                                    vad_filter=False, condition_on_previous_text=False, beam_size=5, temperature=0.0,
                                    max_new_tokens=min(440, int(seconds * 27) + 25))
        found = list(found)
        shift = a / 16000 - 0.2
        words = [{"s": round(float(w.start) + shift, 2), "e": round(float(w.end) + shift, 2), "w": w.word.strip()}
                 for n, g in enumerate(found) if n == 0 or g.avg_logprob > -0.4
                 for w in g.words or [] if w.word.strip()]
        piece = {"s": round(a / 16000, 2), "e": round(b / 16000, 2), "w": words,
                 "sure": round(float(found[0].avg_logprob), 2) if found else -9.0}
        left = takes.clean_words(list(words), piece["sure"], piece["e"])
        return piece, len(left) / seconds < 6.5 and (bool(left) or seconds < 1.2)

    try:
        pieces, todo, done = [], sum(c["end"] - c["start"] + 32000 for c in spoken), 0
        say("listen")
        for c in spoken:
            a, b = c["start"], c["end"]
            piece, good = hear(a, b, 1500 if b - a < 13 * 16000 else 3000)
            if not good and b - a < 13 * 16000:
                piece, good = hear(a, b, 3000)
            pieces.append(piece)
            done += b - a + 32000
            say("listen", done / todo)
            print(f"\r  listening... {int(100 * done / todo)}%", end="", flush=True)
    finally:
        if pad_or_trim:
            inside.pad_or_trim = pad_or_trim
    print()
    return pieces


# ---------- step 2: choose takes ----------
def refine(phrases, audio):
    """Move line edges out to where the sound really stops, so words are not clipped."""
    import numpy as np
    db, limit = loudness(audio)
    n = len(db)
    for i, p in enumerate(phrases):
        lo = phrases[i - 1]["e"] if i else 0.0
        hi = phrases[i + 1]["s"] if i + 1 < len(phrases) else n / 100
        a, b = min(int(p["s"] * 100), n), min(int(p["e"] * 100), n)
        a0, b0 = max(int(lo * 100), a - 25), min(int(hi * 100), b + 40, n)
        while a > a0 and db[a - 1] > limit:
            a -= 1
        while b < b0 and db[b] > limit:
            b += 1
        busy = np.convolve(db[a:b] > limit, np.ones(8), "valid") >= 5 if b - a > 30 else []
        spots = np.flatnonzero(busy)                # leave out silence before the first and after the last word
        if len(spots):
            a, b = max(a, a + int(spots[0]) - 2), min(b, a + int(spots[-1]) + 8 + 4)
        first, last = p["words"][0], p["words"][-1]
        if first["e"] - first["s"] > 0.7:           # a word this long hides a pause: start after the pause
            for x in range(min(int(first["e"] * 100), b) - 25, a - 1, -1):
                if (db[x:x + 25] <= limit + 4).mean() > 0.9:
                    a = x + 23
                    break
        if last["e"] - last["s"] > 0.7:             # the same at the end: stop before the pause
            for x in range(max(int(last["s"] * 100) + 15, a + 30), b - 25):
                if (db[x:x + 25] <= limit + 4).mean() > 0.9:
                    b = x + 5
                    break
        p["s"], p["e"] = a / 100, b / 100


def loudness(audio):
    """Loudness every 0.01 s, and the level above which it counts as sound."""
    import numpy as np
    mono = audio.astype(np.float32).mean(axis=1)
    n = len(mono) // 480
    db = 20 * np.log10(np.sqrt((mono[:n * 480].reshape(n, 480) ** 2).mean(axis=1)) + 1)
    quiet, loud = np.percentile(db, 10), np.percentile(db, 90)
    return db, quiet + 0.3 * (loud - quiet)


def missed_sound(rows, audio):
    """Places with voice-like sound where no words were written down."""
    import numpy as np
    db, limit = loudness(audio)
    on = db > limit
    for r in rows:
        on[max(0, int(r["s"] * 100) - 25):int(r["e"] * 100) + 25] = False
    runs, i = [], 0
    for i in np.flatnonzero(on):
        if runs and i - runs[-1][1] <= 40:
            runs[-1][1] = int(i)
            runs[-1][2] += 1
        else:
            runs.append([int(i), int(i), 1])
    return [(a / 100, (b + 1) / 100) for a, b, hits in runs if b - a >= 80 and hits >= 0.45 * (b - a)]


def tidy(units, audio):
    """Rows for the editor: every take, and places with sound but no words."""
    rows = [{"s": round(u["s"], 2), "e": round(u["e"], 2), "text": u["text"], "keep": u["keep"], "why": u["why"],
             "group": f"g{u['group']}"} for u in units if u["e"] > u["s"]]
    rows += [{"s": a, "e": b, "text": "", "keep": False, "why": "missed", "group": f"m{n}"}
             for n, (a, b) in enumerate(missed_sound(rows, audio))]
    rows.sort(key=lambda r: r["s"])
    for i, r in enumerate(rows):
        r["id"] = f"r{i}"
    return rows


def plan(rows, duration, fps, opts=None):
    """KEEP rows, in the order they are listed -> pieces (in frames).

    a, b: the piece. s, e: where its speech starts and ends. lo, hi: how far the picture
    may be borrowed on each side without showing other speech.
    A row can have its own join settings: zoom and smooth for the join before it, pause after it."""
    o = dict(DEFAULTS, **(opts or {}))
    total = int(duration * fps)
    pieces, previous = [], None
    for r in rows:
        s, e = r["s"], r["e"]
        if not r["keep"] or e <= s:
            continue
        others = [q for q in rows if q is not r]
        before = max([q["e"] for q in others if q["e"] <= s + 0.02], default=0.0)
        after = min([q["s"] for q in others if q["s"] >= e - 0.02], default=duration)
        before, after = min(before, s), max(after, e)
        start, end = max(0, s - PAD_BEFORE, before), min(duration, e + (r.get("pause") or o["pause"]), after)
        same_shot = previous and not r.get("split") and previous["s"] <= s and (
            s <= previous["e"] + 0.02 or (abs(before - previous["e"]) < 0.021 and s - before <= MAX_PAUSE))
        if same_shot:
            pc = pieces[-1]
            pc["ids"].append(r["id"])
            if e < previous["e"]:
                continue
        else:
            pc = {"ids": [r["id"]], "hard": bool(r.get("hard")), "zoom": r.get("zoom") or 0.0,
                  "smooth": r.get("smooth") or o["smooth"], "a": round(start * fps),
                  "s": round(s * fps), "lo": round(before * fps)}
            pieces.append(pc)
        pc["b"] = min(total, round(end * fps))
        pc["e"], pc["hi"] = round(e * fps), min(total, round(after * fps))
        previous = r
    return [p for p in pieces if p["b"] - p["a"] >= 2]


# ---------- step 3: picture and sound ----------
def tone_map(hdr):
    t = "arib-std-b67" if hdr == "hlg" else "smpte2084"
    return [f"zscale=tin={t}:pin=bt2020:min=bt2020nc:t=linear:npl=300", "format=gbrpf32le",
            "zscale=p=bt709", "tonemap=mobius:desat=0", "zscale=t=bt709:m=bt709:r=tv", "format=yuv420p"]


def video_filter(num, den, hdr, o, raw=False):
    """raw: leave the picture as the video stores it (yuv420p). Only the joins need real colours, so this is faster."""
    f = [f"fps={num}/{den}", "scale=iw*sar:ih,setsar=1",
         f"scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=increase:flags=lanczos",
         f"crop={WIDTH}:{HEIGHT}"]
    if hdr:
        f += tone_map(hdr)
    if o["bright"] != 1 or o["colour"] != 1:
        f.append(f"eq=gamma={o['bright']:.3f}:saturation={o['colour']:.3f}")
    if raw:
        return ",".join(f + ["scale=in_color_matrix=bt709:out_color_matrix=bt709:out_range=tv", "format=yuv420p"])
    return ",".join(f + ["scale=in_color_matrix=bt709", "format=bgr24"])


TO_BGR = ((1.164384, 2.112402, 0.0, -289.017566), (1.164384, -0.213249, -0.532909, 76.878080),
          (1.164384, 0.0, 1.792741, -248.100994))
TO_YUV = ((0.062007, 0.614231, 0.182586, 16.0), (0.439216, -0.338572, -0.100644, 128.0),
          (-0.040274, -0.398942, 0.439216, 128.0))


def planes(raw):
    """The three parts of a stored picture: light, and two half-size colour parts."""
    a, b = WIDTH * HEIGHT, WIDTH * HEIGHT // 4
    return (raw[:a].reshape(HEIGHT, WIDTH), raw[a:a + b].reshape(HEIGHT // 2, WIDTH // 2),
            raw[a + b:].reshape(HEIGHT // 2, WIDTH // 2))


def raw_to_bgr(raw):
    import cv2, numpy as np
    y, u, v = planes(raw)
    u, v = (cv2.resize(x, (WIDTH, HEIGHT), interpolation=cv2.INTER_LINEAR) for x in (u, v))
    out = cv2.transform(cv2.merge((y, u, v)).astype(np.float32), np.float32(TO_BGR))
    return np.clip(out + 0.5, 0, 255).astype(np.uint8)


def bgr_to_raw(img):
    import cv2, numpy as np
    out = cv2.transform(img.astype(np.float32), np.float32(TO_YUV))
    small = cv2.resize(out[..., 1:], (WIDTH // 2, HEIGHT // 2), interpolation=cv2.INTER_AREA)
    whole = np.concatenate((out[..., 0].ravel(), small[..., 0].ravel(), small[..., 1].ravel()))
    return np.clip(whole + 0.5, 0, 255).astype(np.uint8)


def read_frames(ff, video, first, count, num, den, vf):
    import numpy as np
    raw_kind = vf.endswith("yuv420p")
    size = WIDTH * HEIGHT * 3 // (2 if raw_kind else 1)
    with tempfile.TemporaryFile() as err:
        p = subprocess.Popen([ff, "-v", "error", "-ss", f"{max(0, first * den / num - 0.005):.6f}", "-i", str(video),
                              "-map", "0:v:0", "-an", "-vf", vf, "-frames:v", str(count),
                              "-f", "rawvideo", "-"], stdout=subprocess.PIPE, stderr=err)
        last = None
        try:
            for _ in range(count):
                raw = p.stdout.read(size)
                if len(raw) == size:
                    last = np.frombuffer(raw, np.uint8)
                    last = last if raw_kind else last.reshape(HEIGHT, WIDTH, 3)
                elif last is None:
                    err.seek(0)
                    sys.exit("Could not read the picture:\n" + err.read().decode("utf-8", "replace"))
                yield last                          # a missing end frame repeats the last one
        finally:                                    # also when it is stopped early, or the video stays "in use"
            p.stdout.close()
            p.kill()
            p.wait()


class Morph:
    """Optical-flow blend from one frame to another."""
    def __init__(self):
        import cv2, numpy as np
        self.cv, self.np = cv2, np
        self.dis = cv2.DISOpticalFlow_create(cv2.DISOPTICAL_FLOW_PRESET_MEDIUM)
        self.x, self.y = np.meshgrid(np.arange(WIDTH, dtype=np.float32), np.arange(HEIGHT, dtype=np.float32))

    def flow(self, a, b):
        cv = self.cv
        small = [cv.cvtColor(cv.resize(i, (WIDTH // 2, HEIGHT // 2), interpolation=cv.INTER_AREA),
                             cv.COLOR_BGR2GRAY) for i in (a, b)]
        f = cv.GaussianBlur(self.dis.calc(small[0], small[1], None), (0, 0), 5)
        return cv.resize(f, (WIDTH, HEIGHT)) * 2

    def warp(self, img, f, t):
        cv = self.cv
        fx, fy = cv.split(f)
        return cv.remap(img, cv.scaleAdd(fx, t, self.x), cv.scaleAdd(fy, t, self.y),
                        cv.INTER_LINEAR, borderMode=cv.BORDER_REPLICATE)

    def clash(self, a, b, fa, fb):
        """1 where the two pictures do not fit together even after warping (moved hands), 0 where they do."""
        cv, np = self.cv, self.np
        x, y = self.warp(a, fa, 0.5), self.warp(b, fb, 0.5)
        size = (WIDTH // 8, HEIGHT // 8)
        blue, green, red = cv.split(cv.absdiff(x, y))
        d = cv.resize(cv.max(cv.max(blue, green), red).astype(np.float32), size, interpolation=cv.INTER_AREA)
        bad = (cv.blur(d, (5, 5)) > CLASH).astype(np.uint8)
        # thin edges (hair, cap, collar) blend well: only solid shapes, like a hand, count
        bad = cv.morphologyEx(bad, cv.MORPH_OPEN, cv.getStructuringElement(cv.MORPH_ELLIPSE, (SOLID, SOLID)))
        bad = cv.morphologyEx(bad, cv.MORPH_CLOSE, np.ones((9, 9), np.uint8))
        return cv.dilate(bad, np.ones((9, 9), np.uint8))

    def rank(self, outs, ins):
        """All pairs of an outgoing and an incoming picture, best first, judged quickly on quarter-size pictures."""
        cv, np = self.cv, self.np
        w, h = WIDTH // 4, HEIGHT // 4
        dis = cv.DISOpticalFlow_create(cv.DISOPTICAL_FLOW_PRESET_FAST)
        x, y = np.meshgrid(np.arange(w, dtype=np.float32), np.arange(h, dtype=np.float32))
        half = lambda i, f: cv.remap(i, x + f[..., 0] / 2, y + f[..., 1] / 2, cv.INTER_LINEAR, borderMode=cv.BORDER_REPLICATE)
        flow = lambda p, q: cv.GaussianBlur(dis.calc(p, q, None), (0, 0), 2.5)
        small = [[cv.resize(i, (w, h), interpolation=cv.INTER_AREA) for i in group] for group in (outs, ins)]
        grey = [[cv.cvtColor(i, cv.COLOR_BGR2GRAY) for i in group] for group in small]
        found = []
        for m in range(len(outs)):
            for n in range(len(ins)):
                a, b = grey[0][m], grey[1][n]
                d = cv.absdiff(half(small[0][m], flow(b, a)), half(small[1][n], flow(a, b))).max(axis=2)
                d = cv.blur(cv.resize(d, (WIDTH // 8, HEIGHT // 8), interpolation=cv.INTER_AREA), (5, 5))
                bad = cv.dilate(cv.morphologyEx((d > CLASH).astype(np.uint8), cv.MORPH_OPEN,
                                cv.getStructuringElement(cv.MORPH_ELLIPSE, (SOLID, SOLID))), np.ones((9, 9), np.uint8))
                found.append((10 * float(bad[:int(bad.shape[0] * 0.55)].mean()) + float(bad.mean()), m, n))
        return [(m, n) for _, m, n in sorted(found)]

    def __call__(self, a, b, t):
        cv, np = self.cv, self.np
        fa, fb = self.flow(b, a), self.flow(a, b)
        bad = self.clash(a, b, fa, fb)
        e = t * t * (3 - 2 * t)
        mixed = cv.addWeighted(self.warp(a, fa, e), 1 - e, self.warp(b, fb, 1 - e), e, 0)
        if not bad.any():
            return mixed
        # moved hands are never mixed: they switch from one picture to the other in a single frame
        m = cv.resize(cv.GaussianBlur(bad.astype(np.float32), (0, 0), 1.6), (WIDTH, HEIGHT))
        x, y, w, h = cv.boundingRect((m > 0).astype(np.uint8))      # only this part changes
        part, m = np.s_[y:y + h, x:x + w], m[y:y + h, x:x + w, None]
        mixed[part] = (mixed[part] * (1 - m) + (a if t < 0.5 else b)[part] * m).round().astype(np.uint8)
        return mixed


def pick_frames(ff, video, wanted, num, den, vf):
    """The wanted frame numbers, which only ever go up, in one pass over the video."""
    source = read_frames(ff, video, wanted[0], wanted[-1] - wanted[0] + 1, num, den, vf)
    at, frame = wanted[0] - 1, None
    try:
        for f in wanted:
            while at < f:
                frame, at = next(source), at + 1
            yield frame
    finally:
        source.close()


def small_frames(ff, video, first, count, num, den):
    """Tiny grey pictures, only used to compare poses."""
    import numpy as np
    w, h = (WIDTH // 10) // 2 * 2, (HEIGHT // 10) // 2 * 2
    raw = subprocess.run([ff, "-v", "error", "-ss", f"{max(0, first * den / num - 0.005):.6f}", "-i", str(video),
                          "-map", "0:v:0", "-an", "-vf", f"fps={num}/{den},scale={w}:{h}:flags=area,format=gray",
                          "-frames:v", str(count), "-f", "rawvideo", "-"], stdout=subprocess.PIPE).stdout
    got = len(raw) // (w * h)
    return np.frombuffer(raw[:got * w * h], np.uint8).reshape(got, h, w).astype(np.float32)


def set_length(j, smooth, fps):
    """How many frames on each side of the join are blended. 0 = plain cut."""
    j["half"] = min(round(smooth * fps / 2), j["wo"], j["wi"]) if j["fits"] and smooth > 0 else 0
    return j


def is_smooth(q, o):
    """Should the join before piece q be smooth, if the pictures fit? A plain cut or a zoom never is."""
    return not q["hard"] and not q.get("zoom") and q.get("smooth", o["smooth"]) > 0


def make_join(ff, video, p, q, num, den, o, vf, morph, halt=None):
    """How the picture crosses from piece p to piece q. The sound is not touched.

    In the silence around the join the picture may run a little faster, to reach a moment where the
    pose (above all the hands) is alike on both sides. If most of the picture still does not match,
    or anything around the face, the join becomes a plain cut."""
    import numpy as np
    fps = num / den
    wo = min(max(p["b"] - p["e"], round(0.13 * fps)), (p["b"] - p["a"]) // 2)
    wi = min(max(q["s"] - q["a"], round(0.13 * fps)), (q["b"] - q["a"]) // 2)
    j = {"wo": wo, "wi": wi, "out": p["b"], "in": q["a"], "half": 0, "fits": False, "clash": 0.0, "face": 0.0,
         "p": p["b"], "q": q["a"], "hi": max(p["hi"], p["b"]), "lo": min(q["lo"], q["a"])}
    if not is_smooth(q, o) or wo < 2 or wi < 2:
        return j
    if o["match"]:
        start, stop = p["b"] - wo, q["a"] + wi
        o_lo, o_hi = start + (wo + 1) // 2, max(p["b"], min(j["hi"] - 1, p["b"] + round(0.7 * fps), start + 5 * wo))
        i_lo, i_hi = min(q["a"], max(j["lo"], q["a"] - round(0.7 * fps), stop - 5 * wi)), stop - (wi + 1) // 2
        out = small_frames(ff, video, o_lo, o_hi - o_lo + 1, num, den)
        into = small_frames(ff, video, i_lo, i_hi - i_lo + 1, num, den)
        best = None
        for x in range(len(out)):
            for y in range(len(into)):
                d = np.abs(out[x] - into[y])
                rush = max(1, (o_lo + x - start) / wo) + max(1, (stop - i_lo - y) / wi) - 2
                cost = float(d.mean() + 0.15 * np.sqrt((d ** 2).mean())) * (1 + 0.08 * rush)
                if best is None or cost < best[0]:
                    best = (cost, o_lo + x, i_lo + y)
        if best:
            j["out"], j["in"] = best[1], best[2]
    a, b = (next(read_frames(ff, video, f, 1, num, den, vf)) for f in (out_frame(j, 0), in_frame(j, 0)))
    bad = morph.clash(a, b, morph.flow(b, a), morph.flow(a, b))
    j["clash"], j["face"] = float(bad.mean()), float(bad[:int(bad.shape[0] * 0.55)].mean())
    if j["clash"] <= MAX_CLASH and j["face"] <= MAX_FACE:
        j["fits"] = True
    elif o["match"]:
        second_try(ff, video, p, q, num, den, vf, morph, j, halt)
    return set_length(j, q.get("smooth", o["smooth"]), fps)                                        # otherwise a plain cut, still at the best matching pose


def second_try(ff, video, p, q, num, den, vf, morph, j, halt=None):
    """The best match on small pictures would be a plain cut. Look again, at full size, for the moment
    where the head fits best. It may start a few frames before the last word ends, because the head
    often moves away right after it. Leaves j unchanged if nothing fits."""
    fps = num / den
    wo = min(j["wo"] + max(1, round(0.13 * fps)), (p["b"] - p["a"]) // 2)
    wi, start, stop = j["wi"], p["b"] - wo, q["a"] + j["wi"]
    step = max(1, round(fps / 15))
    o_lo, o_hi = start + max(1, wo // 4), max(p["b"], min(j["hi"] - 1, p["b"] + round(0.4 * fps)))
    i_lo, i_hi = min(q["a"], max(j["lo"], stop - 5 * wi)), stop - (wi + 1) // 2
    outs, ins = list(range(o_lo, o_hi + 1, step))[:10], list(range(i_hi, i_lo - 1, -step))[:10][::-1]
    into = [f.copy() for f in pick_frames(ff, video, ins, num, den, vf)]
    from_ = [f.copy() for f in pick_frames(ff, video, outs, num, den, vf)]
    best = None
    for tried, (m, n) in enumerate(morph.rank(from_, into)):    # the full check is slow: start with the most likely pairs
        if best and tried >= LIKELY:
            break
        if halt and halt():
            raise Stopped()
        x, y, a, b = outs[m], ins[n], from_[m], into[n]
        bad = morph.clash(a, b, morph.flow(b, a), morph.flow(a, b))
        clash, face = float(bad.mean()), float(bad[:int(bad.shape[0] * 0.55)].mean())
        if clash > MAX_CLASH or face > MAX_FACE:
            continue
        rush = max(1, (x - start) / wo) + max(1, (stop - y) / wi) - 2
        cost = 10 * face + clash + 0.01 * rush
        if best is None or cost < best[0]:
            best = (cost, x, y, clash, face)
    if best:
        j.update(wo=wo, out=best[1], clash=best[3], face=best[4], fits=True)
        j["in"] = best[2]


def out_frame(j, t):
    """Picture of the outgoing piece, t frames after the join (negative = before it)."""
    start = j["p"] - j["wo"]
    if t < -j["wo"]:
        return j["p"] + t
    f = start + (t + j["wo"]) * (j["out"] - start) / j["wo"] if t < 0 else j["out"] + t
    return max(0, min(round(f), max(j["hi"], j["out"]) - 1))


def in_frame(j, t):
    stop = j["q"] + j["wi"]
    if t > j["wi"]:
        return j["q"] + t
    f = stop - (j["wi"] - t) * (stop - j["in"]) / j["wi"] if t > 0 else j["in"] + t
    return max(0, j["lo"] if j["lo"] < j["in"] else j["in"], round(f))


class Stopped(Exception):
    pass


def closer(frame, amount):
    """The stored picture moved in a little, towards the face."""
    import cv2, numpy as np
    k, parts = 1 + amount, []
    for part in planes(frame):
        h, w = part.shape
        x, y = w * 0.5 - 0.5, h * 0.4 - 0.5
        parts.append(cv2.warpAffine(part, np.float32([[k, 0, x - k * x], [0, k, y - k * y]]), (w, h),
                                    flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE).ravel())
    return np.concatenate(parts)


def render(ff, video, audio, pieces, num, den, total, hdr, out, tmp, opts=None, progress=None, stop=None,
           decide=None, small=False):
    """decide(p, q): a join that was worked out before. small: a quick half-size file, to look at one join."""
    import numpy as np
    o = dict(DEFAULTS, **(opts or {}))
    fps, vf = num / den, video_filter(num, den, hdr, o)
    report = progress or (lambda x: print(f"\r  making the video... {int(100 * x)}%", end="", flush=True))
    smooth = any(is_smooth(q, o) for q in pieces[1:])
    base = 0.12 if smooth else 0.0
    morph, joins = Morph() if smooth else None, []
    zooms = [0.0] + [0.0 if q["hard"] else q.get("zoom") or 0.0 for q in pieces[1:]]
    for n, (p, q) in enumerate(zip(pieces, pieces[1:])):
        if stop and stop():
            raise Stopped()
        joins.append(decide(p, q) if decide else make_join(ff, video, p, q, num, den, o, vf, morph, stop))
        report(base * (n + 1) / (len(pieces) - 1))
    if joins and not small:
        done, near = sum(1 for x in joins if x["half"]), sum(1 for z in zooms if z)
        print(f"\n  joins: {done} smooth, {near} zoom, {len(joins) - done - near} plain")
    cuts = [(p["a"], p["b"]) for p in pieces]
    vf = video_filter(num, den, hdr, o, True)       # from here on the picture stays as it is stored
    # sound: cut only, 10 ms fades
    parts, fade, done = [], 480, 0
    ramp = np.linspace(0, 1, fade, dtype=np.float32)[:, None]
    for a, b in cuts:
        done += b - a
        need = round(done * 48000 / fps) - sum(map(len, parts))
        start = round(a * 48000 / fps)
        part = audio[start:start + need].astype(np.float32)
        if len(part) < need:
            part = np.pad(part, ((0, need - len(part)), (0, 0)))
        part[:fade] *= ramp
        part[-fade:] *= ramp[::-1]
        parts.append(np.round(part).astype(np.int16))
    wav = Path(tmp) / "cut.wav"
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(audio.shape[1]); w.setsampwidth(2); w.setframerate(48000)
        w.writeframes(np.concatenate(parts).tobytes())

    unfinished = out.with_name(out.stem + ".unfinished.mp4")
    enc = subprocess.Popen([ff, "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "yuv420p", "-s", f"{WIDTH}x{HEIGHT}",
                            "-r", f"{num}/{den}", "-i", "-", "-i", str(wav), "-vf",
                            ("scale=iw/2:-2," if small else "") + "setparams=color_primaries=bt709:"
                            "color_trc=bt709:colorspace=bt709:range=tv", "-c:v", "libx264",
                            "-crf", str(QUALITY), "-preset", "ultrafast" if small else SPEED, "-colorspace", "bt709", "-color_primaries",
                            "bt709", "-color_trc", "bt709", "-color_range", "tv", "-c:a", "aac", "-b:a", "256k",
                            "-movflags", "+faststart", str(unfinished)], stdin=subprocess.PIPE)
    try:
        tail, written = [], 0
        for i, (a, b) in enumerate(cuts):
            before = joins[i - 1] if i else None
            after = joins[i] if i < len(joins) else None
            hin, hout = before["half"] if before else 0, after["half"] if after else 0
            first, last = a - hin, b + hout
            wanted = [in_frame(before, f - a) if before and f - a <= before["wi"] else
                      out_frame(after, f - b) if after and f - b >= -after["wo"] else f for f in range(first, last)]
            new_tail = []
            # a zoom is back to normal before the next join begins, so that join is not disturbed
            rest = max(1, pieces[i].get("full", b - a) - (after["wo"] + hout if after else 0))
            for k, frame in enumerate(pick_frames(ff, video, wanted, num, den, vf)):
                if k < 2 * hin:                     # inside the join coming in
                    frame = bgr_to_raw(morph(raw_to_bgr(tail[k]), raw_to_bgr(frame), (k + 1) / (2 * hin + 1)))
                elif zooms[i] and k < rest:
                    frame = closer(frame, zooms[i] * (1 + np.cos(np.pi * k / rest)) / 2)
                if first + k >= b - hout:           # save for the next join
                    new_tail.append(frame)
                    continue
                enc.stdin.write(frame.tobytes())
                written += 1
                if written % 10 == 0:
                    if stop and stop():
                        raise Stopped()
                    report(min(0.99, base + (1 - base) * written / done))
            tail = new_tail
        enc.stdin.close()
        if enc.wait():
            sys.exit("The video could not be saved. Is the disk full?")
        os.replace(unfinished, out)
    except BaseException:
        enc.kill()
        enc.wait()
        unfinished.unlink(missing_ok=True)
        raise
    report(1.0)
    return done / fps


def free_name(folder, stem):
    n = 1
    while True:
        path = folder / (f"{stem}_clean.mp4" if n == 1 else f"{stem}_clean_v{n}.mp4")
        if not path.exists():
            return path
        n += 1


def prepare(video, tmp, fresh=False, say=lambda step, part=0.0: None):
    """Everything the editor needs to know about one video. Listens to it only the first time."""
    global WIDTH, HEIGHT
    say("sound")
    ff = find_ffmpeg()
    num, den, duration, hdr = probe(ff, video)
    WIDTH, HEIGHT = output_size(ff, video)
    print(f"{video.name}: {duration:.0f} seconds, {num / den:.2f} fps, {'HDR' if hdr else 'normal colour'}, {WIDTH}x{HEIGHT}")
    work = TOOL / "editor-files"
    work.mkdir(exist_ok=True)
    cache, edit = (work / f"{video.stem}_{video.stat().st_size}_{x}.json" for x in ("heard", "edit"))
    finished = TOOL / "finished-videos"
    finished.mkdir(exist_ok=True)
    print("Reading the sound...")
    wav, audio = load_audio(ff, video, tmp)
    if cache.exists() and not fresh:
        pieces = json.loads(cache.read_text(encoding="utf-8"))
    else:
        pieces = transcribe(ff, wav, duration, say)
        cache.write_text(json.dumps(pieces, ensure_ascii=False), encoding="utf-8")
    say("takes")

    def first_choice():
        """The tool's own choice, before you change anything."""
        units = takes.pick(takes.pieces_to_units(pieces))
        if units:
            refine(units, audio)
        return tidy(units, audio)

    bright = BRIGHTNESS_HDR if hdr else BRIGHTNESS_SDR
    opts = dict(DEFAULTS, bright=bright)
    saved = json.loads(edit.read_text(encoding="utf-8")) if edit.exists() and not fresh else {}
    if saved.get("made") == FIRST_CUT:
        rows = saved["rows"]
        opts.update(saved["opts"])
        for k, (low, high) in LIMITS.items():
            opts[k] = min(high, max(low, opts[k]))
    else:
        rows = first_choice()                       # new, or chosen by an older and weaker version
    return dict(ff=ff, video=video, audio=audio, num=num, den=den, duration=duration, hdr=hdr, tmp=tmp,
                finished=finished, edit=edit, opts=opts, rows=rows, first_choice=first_choice, default_bright=bright)


def main():
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("video", type=Path)
    ap.add_argument("--auto", action="store_true", help="make the video at once, without opening the editor")
    ap.add_argument("--fresh", action="store_true", help="forget earlier choices and listen again")
    args = ap.parse_args()
    video = args.video.resolve()
    if not video.is_file():
        sys.exit(f"Cannot find {video}")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        x = prepare(video, tmp, args.fresh)
        if not args.auto:
            import editor
            editor.run(x)
            return
        fps = x["num"] / x["den"]
        total = int(x["duration"] * fps)
        pieces = plan(x["rows"], total / fps, fps, x["opts"])
        if not pieces:
            sys.exit("No line is marked KEEP.")
        print(f"{len(pieces)} pieces, {len(pieces) - 1} joins, {sum(p['b'] - p['a'] for p in pieces) / fps:.1f} seconds")
        out = free_name(x["finished"], video.stem)
        render(x["ff"], video, x["audio"], pieces, x["num"], x["den"], total, x["hdr"], out, tmp, x["opts"])
    print(f"\nDONE: {out}")


if __name__ == "__main__":
    main()
