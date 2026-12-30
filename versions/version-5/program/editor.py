"""The editor page for the Clean Video Tool. It runs only on this computer (address 127.0.0.1)."""
import hashlib, json, os, re, secrets, subprocess, tempfile, threading, traceback, webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import __main__ as main_module
cv = main_module if hasattr(main_module, "make_join") else __import__("clean_video")


def clean_opts(raw, base):
    o = dict(base)
    for k, (lo, hi) in cv.LIMITS.items():
        if k in raw:
            o[k] = min(hi, max(lo, float(raw[k])))
    if "match" in raw:
        o["match"] = bool(raw["match"])
    return o


def clean_rows(raw, duration):
    def own(r, k):                                  # a setting of one join, or None = the same as all
        lo, hi = cv.JOIN_LIMITS[k]
        return round(min(hi, max(lo, float(r[k]))), 3) if r.get(k) else None
    rows = []
    for r in raw:
        s, e = max(0.0, float(r["s"])), min(duration, float(r["e"]))
        rows.append({"id": str(r["id"])[:20], "s": round(s, 2), "e": round(e, 2), "text": str(r.get("text", ""))[:3000],
                     "keep": bool(r["keep"]), "why": str(r.get("why", ""))[:40], "group": str(r.get("group", ""))[:20],
                     "hard": bool(r.get("hard")), "split": bool(r.get("split")),
                     **{k: own(r, k) for k in cv.JOIN_LIMITS}})
    return rows


class Editor:
    def __init__(self, info):
        self.app = False
        self.key = secrets.token_urlsafe(16)
        self.__dict__.update(info)
        self.lock = threading.Lock()
        self.fps = self.num / self.den
        self.total = int(self.duration * self.fps)
        self.length = self.total / self.fps
        work = cv.TOOL / "editor-files"
        work.mkdir(exist_ok=True)
        st = self.video.stat()
        self.preview = work / f"{self.video.stem}_{st.st_size}_preview.mp4"
        self.preview_state = {"ready": self.preview.exists(), "part": 1.0 if self.preview.exists() else 0.0, "error": ""}
        self.job = {"state": "idle", "part": 0.0, "file": "", "error": "", "seconds": 0}
        self.stop = threading.Event()
        self.closed, self.maker = False, None
        self.known, self.todo, self.checking = {}, {}, None      # joins worked out, joins still to do
        self.heavy, self.hurry, self.wake = threading.RLock(), 0, threading.Event()
        threading.Thread(target=self.checker, daemon=True).start()

    # ---- small copy of the video that every browser can play ----
    def make_preview(self):
        if self.preview_state["ready"]:
            return
        k = 480 / min(cv.WIDTH, cv.HEIGHT)
        w, h = 2 * round(cv.WIDTH * k / 2), 2 * round(cv.HEIGHT * k / 2)
        f = [f"fps={'30' if self.fps > 31 else f'{self.num}/{self.den}'}", "scale=iw*sar:ih,setsar=1",
             f"scale={w}:{h}:flags=bilinear"]
        if self.hdr:
            f += cv.tone_map(self.hdr)
        f.append("format=yuv420p")
        part = self.preview.with_suffix(".part.mp4")
        cmd = [self.ff, "-y", "-v", "error", "-progress", "pipe:1", "-i", str(self.video), "-map", "0:v:0", "-map", "0:a:0",
               "-vf", ",".join(f), "-af", "aresample=async=1:first_pts=0", "-ar", "48000", "-c:v", "libx264", "-preset",
               "ultrafast", "-crf", "24", "-g", "10", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(part)]
        try:
            with tempfile.TemporaryFile() as err:
                p = self.maker = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=err, text=True)
                if self.closed:
                    p.kill()
                for line in p.stdout:
                    m = re.match(r"out_time_us=(\d+)", line)
                    if m:
                        self.preview_state["part"] = min(0.99, int(m.group(1)) / 1e6 / self.duration)
                if p.wait():
                    err.seek(0)
                    raise RuntimeError(err.read().decode("utf-8", "replace")[-400:])
            os.replace(part, self.preview)
            self.preview_state.update(ready=True, part=1.0)
        except Exception as exc:
            if self.closed:
                part.unlink(missing_ok=True)
                return
            self.preview_state["error"] = str(exc)
            print("\nThe preview could not be made:", exc)

    def close(self):
        """Another video is opened, or this one is deleted: stop the preview if it is still being made."""
        self.closed = True
        if self.maker and self.maker.poll() is None:
            self.maker.kill()
            self.maker.wait()
        self.stop.set()
        self.wake.set()
        if self.heavy.acquire(timeout=20):          # the join check lets go of the video
            self.heavy.release()

    # ---- join check: is every join smooth, or may it look abrupt? ----
    def join_key(self, p, q):
        return tuple(x[k] for x in (p, q) for k in ("a", "b", "s", "e", "lo", "hi")) + (self.opts["match"],)

    def decide(self, p, q, stop=None):
        """Work out one join, or take it from the ones done before. The final video uses the same answer."""
        key = self.join_key(p, q)
        if not cv.is_smooth(q, self.opts):
            return cv.make_join(self.ff, self.video, p, q, self.num, self.den, self.opts, "", None)
        if key not in self.known:
            o = dict(self.opts, bright=self.default_bright, colour=1.0)
            vf = cv.video_filter(self.num, self.den, self.hdr, o)
            self.known[key] = cv.make_join(self.ff, self.video, p, q, self.num, self.den, o, vf, cv.Morph(), stop)
        return cv.set_length(dict(self.known[key]), q["smooth"], self.fps)

    def join_state(self, p, q, first=False):
        if q["hard"]:
            return "plain"
        if q["zoom"]:
            return "zoom"
        if not cv.is_smooth(q, self.opts):
            return "plain"
        key = self.join_key(p, q)
        if key in self.known:
            return self.known[key].get("state") or ("smooth" if self.known[key]["fits"] else "abrupt")
        if first or key not in self.todo:
            old = {} if first else self.todo
            self.todo = {**old, key: (p, q), **({k: v for k, v in self.todo.items() if k != key} if first else {})}
        self.wake.set()
        return "wait"

    def checker(self):
        """Works in the background, and steps aside when you watch a join or make the video."""
        while not self.closed:
            self.wake.wait()
            if self.closed:
                return
            if self.hurry or self.job["state"] == "working" or not self.preview_state["ready"] and not self.preview_state["error"]:
                threading.Event().wait(0.3)
                continue
            with self.lock:
                key = next(iter(self.todo), None)
                if key is None:
                    self.wake.clear()
                    continue
                p, q = self.todo[key]
            try:
                with self.heavy:
                    self.decide(p, q, lambda: self.closed or self.hurry or self.job["state"] == "working")
            except cv.Stopped:
                continue
            except BaseException:                   # never let one join stop the others
                if self.closed:
                    return
                traceback.print_exc()
                self.known[key] = {"state": "unknown", "fits": False, "half": 0, "wo": 0, "wi": 0, "out": p["b"], "in": q["a"],
                                   "p": p["b"], "q": q["a"], "hi": p["b"], "lo": q["a"], "clash": 0.0, "face": 0.0}
            with self.lock:
                self.todo.pop(key, None)

    def joins(self, pieces, fresh=False):
        if fresh:                                   # the lines changed: forget joins that are gone
            self.todo = {}
        return [{"id": q["ids"][0], "before": p["ids"][-1], "state": self.join_state(p, q)} for p, q in zip(pieces, pieces[1:])]

    def joins_now(self):
        with self.lock:
            return {"joins": self.joins(cv.plan(self.rows, self.length, self.fps, self.opts))}

    def find_join(self, rows, line):
        pieces = cv.plan(rows, self.length, self.fps, self.opts)
        n = next((n for n, x in enumerate(pieces) if n and x["ids"][0] == line), None)
        if n is None:
            raise ValueError("There is no join before this line any more.")
        return pieces, n

    def clip(self, body):
        """A short video of one join, made exactly like the final video."""
        with self.lock:
            pieces, n = self.find_join(self.rows, str(body["id"]))
            if self.job["state"] == "working":
                raise ValueError("Wait until your video is finished.")
            opts, side = dict(self.opts), round(1.3 * self.fps)
        p, q = pieces[n - 1], pieces[n]
        name = hashlib.sha256(repr((self.join_key(p, q), q["hard"], q["zoom"], q["smooth"], opts)).encode()).hexdigest()[:20] + ".mp4"
        folder = Path(self.tmp) / "joins"
        folder.mkdir(exist_ok=True)
        if not (folder / name).exists():
            self.hurry += 1
            try:
                with self.heavy:
                    if not (folder / name).exists():
                        halt = lambda: self.closed or self.job["state"] == "working"
                        j = self.decide(p, q, halt)
                        short = [dict(p, a=max(p["a"], p["b"] - side)), dict(q, b=min(q["b"], q["a"] + side), full=q["b"] - q["a"])]
                        cv.render(self.ff, self.video, self.audio, short, self.num, self.den, self.total, self.hdr,
                                  folder / name, folder, opts, lambda x: None, halt, lambda *_: j, True)
            except cv.Stopped:
                raise ValueError("Stopped, because your video is being made.")
            finally:
                self.hurry -= 1
        return {"file": name}

    def takes(self, body):
        """Other takes of the two lines at a join, and whether the joins would be smooth with them."""
        with self.lock:
            pieces, n = self.find_join(self.rows, str(body["id"]))
            by, found = {r["id"]: r for r in self.rows}, []
            for side, line in (("before", by[pieces[n - 1]["ids"][-1]]), ("after", by[pieces[n]["ids"][0]])):
                if not line["text"]:
                    continue
                others = [r for r in self.rows if r["group"] == line["group"] and r["text"] and not r["keep"]
                          and r["why"] != "broken try" and r["e"] - r["s"] > 0.6 * (line["e"] - line["s"])]
                for r in others[-3:]:               # the latest takes are usually the best
                    rows = [dict(x, keep=x is r) if x["group"] == line["group"] and x["text"] else x for x in self.rows]
                    new = cv.plan(rows, self.length, self.fps, self.opts)
                    at = next((i for i, x in enumerate(new) if r["id"] in x["ids"]), None)
                    if at is None:
                        continue
                    states = [self.join_state(new[i], new[i + 1], True) for i in (at - 1, at) if 0 <= i < len(new) - 1]
                    worst = next((s for s in ("wait", "abrupt", "unknown") if s in states), "smooth")
                    found.append({"id": r["id"], "side": side, "text": r["text"], "s": r["s"], "e": r["e"], "state": worst})
        return {"takes": found}

    def data(self):
        db, limit = cv.loudness(self.audio)
        lo, hi = float(min(db)), float(max(db))
        wave = [round(100 * (float(x) - lo) / max(1.0, hi - lo)) for x in db]
        return {"name": self.video.name, "duration": self.length, "fps": self.fps, "width": cv.WIDTH, "height": cv.HEIGHT,
                "rows": self.rows, "opts": self.opts, "defaultBright": self.default_bright, "zoom": cv.ZOOM, "wave": wave,
                "app": self.app}

    def plan(self, body):
        rows, opts = clean_rows(body["rows"], self.length), clean_opts(body["opts"], self.opts)
        return rows, opts, cv.plan(rows, self.length, self.fps, opts)

    def save(self, body):
        with self.lock:
            rows, opts, pieces = self.plan(body)
            self.rows, self.opts = rows, opts
            part = self.edit.with_name(self.edit.name + ".part")
            part.write_text(json.dumps({"made": cv.FIRST_CUT, "rows": rows, "opts": opts}, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(part, self.edit)
            joins = self.joins(pieces, True)
        return {"joins": joins, "pieces": [{"a": p["a"] / self.fps, "b": p["b"] / self.fps, "ids": p["ids"], "hard": p["hard"],
                                            "zoom": 0 if p["hard"] or not i else p["zoom"]} for i, p in enumerate(pieces)]}

    def start(self, body):
        self.save(body)
        with self.lock:
            if self.job["state"] == "working":
                return self.job
            pieces = cv.plan(self.rows, self.length, self.fps, self.opts)
            if not pieces:
                return {"state": "failed", "error": "No line is marked Keep yet."}
            self.stop.clear()
            out = cv.free_name(self.finished, self.video.stem)
            self.job = {"state": "working", "part": 0.0, "file": out.name, "error": "", "seconds": 0}
            threading.Thread(target=self.work, args=(pieces, dict(self.opts), out, self.job), daemon=True).start()
            return self.job

    def work(self, pieces, opts, out, job):
        print(f"\nMaking {out.name} ...")
        try:
            def progress(x):
                job["part"] = x
                print(f"\r  making the video... {int(100 * x)}%", end="", flush=True)
            with self.heavy:
                job["seconds"] = cv.render(self.ff, self.video, self.audio, pieces, self.num, self.den, self.total, self.hdr,
                                           out, self.tmp, opts, progress, self.stop.is_set,
                                           lambda p, q: self.decide(p, q, self.stop.is_set))
            job["state"] = "done"
            print(f"\nDONE: {out}")
        except cv.Stopped:
            job["state"] = "stopped"
            print("\nStopped.")
        except BaseException as exc:
            job.update(state="failed", error=str(exc) or type(exc).__name__)
            traceback.print_exc()


def handler(ed):
    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def allowed(self):
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
            q = parse_qs(urlparse(self.path).query)
            return host == "127.0.0.1" and secrets.compare_digest((q.get("k") or [""])[0].encode(), ed.key.encode())

        def reply(self, code, body, kind="application/json"):
            if not isinstance(body, bytes):
                body = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", kind + "; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(body)

        def send_video(self, path):
            size = path.stat().st_size
            a, b, code = 0, size - 1, 200
            m = re.match(r"bytes=(\d*)-(\d*)$", self.headers.get("Range") or "")
            if m and (m.group(1) or m.group(2)):
                code = 206
                if m.group(1):
                    a = int(m.group(1))
                    b = min(b, int(m.group(2))) if m.group(2) else b
                else:
                    a = max(0, size - int(m.group(2)))
                if a > b:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
            self.send_response(code)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(b - a + 1))
            if code == 206:
                self.send_header("Content-Range", f"bytes {a}-{b}/{size}")
            self.end_headers()
            with path.open("rb") as f:
                f.seek(a)
                left = b - a + 1
                while left > 0:
                    chunk = f.read(min(262144, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)

        def do_GET(self):
            self.go({"/": lambda: self.reply(200, (cv.PROGRAM / "editor.html").read_bytes(), "text/html"),
                     "/data": lambda: self.reply(200, ed.data()),
                     "/app.ico": lambda: self.reply(200, (cv.TOOL / "app.ico").read_bytes(), "image/x-icon"),
                     "/status": lambda: self.reply(200, {"preview": ed.preview_state, "job": ed.job}),
                     "/joins": lambda: self.reply(200, ed.joins_now()),
                     "/clip.mp4": self.send_clip,
                     "/preview.mp4": lambda: self.send_video(ed.preview),
                     "/finished.mp4": self.send_finished})

        def send_finished(self):
            name = (parse_qs(urlparse(self.path).query).get("f") or [""])[0]
            if ed.job["state"] == "done" and name == ed.job["file"]:
                return self.send_video(ed.finished / ed.job["file"])
            self.reply(404, {"error": "not found"})

        def send_clip(self):
            name = (parse_qs(urlparse(self.path).query).get("f") or [""])[0]
            path = Path(ed.tmp) / "joins" / name
            if re.fullmatch(r"[0-9a-f]{20}\.mp4", name) and path.is_file():
                return self.send_video(path)
            self.reply(404, {"error": "not found"})

        def do_POST(self):
            size = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(min(size, 20_000_000))

            def body():
                return json.loads(raw)

            def reset():
                with ed.lock:
                    ed.rows = ed.first_choice()
                self.reply(200, {"rows": ed.rows})

            def folder():
                if os.name == "nt":
                    os.startfile(ed.finished)
                self.reply(200, {"folder": str(ed.finished)})

            def stop():
                ed.stop.set()
                self.reply(200, {})

            self.go({"/save": lambda: self.reply(200, ed.save(body())), "/make": lambda: self.reply(200, ed.start(body())),
                     "/clip": lambda: self.reply(200, ed.clip(body())), "/takes": lambda: self.reply(200, ed.takes(body())),
                     "/reset": reset, "/folder": folder, "/stop": stop})

        def go(self, routes):
            try:
                if not self.allowed():
                    return self.reply(403, {"error": "Open the editor from the black window."})
                f = routes.get(urlparse(self.path).path)
                f() if f else self.reply(404, {"error": "not found"})
            except (BrokenPipeError, ConnectionError):
                self.close_connection = True
            except Exception as exc:
                traceback.print_exc()
                try:
                    self.reply(500, {"error": str(exc)})
                except Exception:
                    self.close_connection = True
    return H


def run(info):
    ed = Editor(info)
    server = ThreadingHTTPServer(("127.0.0.1", int(os.environ.get("CLEAN_VIDEO_PORT", 0))), handler(ed))
    server.daemon_threads = True
    link = f"http://127.0.0.1:{server.server_address[1]}/?k={ed.key}"
    threading.Thread(target=ed.make_preview, daemon=True).start()
    print("\nThe editor is open in your browser.")
    print("If you don't see it, copy this link into Chrome or Edge:\n  " + link)
    print("\nKEEP THIS WINDOW OPEN while you edit. Your choices are saved by themselves.")
    print("Close this window when your video is finished.\n", flush=True)
    if not os.environ.get("CLEAN_VIDEO_NO_BROWSER"):
        webbrowser.open(link)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
