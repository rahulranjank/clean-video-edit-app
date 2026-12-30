"""The editor page for the Clean Video Tool. It runs only on this computer (address 127.0.0.1)."""
import json, os, re, secrets, subprocess, tempfile, threading, traceback, webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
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
    rows = []
    for r in raw:
        s, e = max(0.0, float(r["s"])), min(duration, float(r["e"]))
        rows.append({"id": str(r["id"])[:20], "s": round(s, 2), "e": round(e, 2), "text": str(r.get("text", ""))[:3000],
                     "keep": bool(r["keep"]), "why": str(r.get("why", ""))[:40], "group": str(r.get("group", ""))[:20],
                     "hard": bool(r.get("hard")), "split": bool(r.get("split"))})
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
               "veryfast", "-crf", "24", "-g", "10", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(part)]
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

    def data(self):
        db, limit = cv.loudness(self.audio)
        lo, hi = float(min(db)), float(max(db))
        wave = [round(100 * (float(x) - lo) / max(1.0, hi - lo)) for x in db]
        return {"name": self.video.name, "duration": self.length, "fps": self.fps, "width": cv.WIDTH, "height": cv.HEIGHT,
                "rows": self.rows, "opts": self.opts, "defaultBright": self.default_bright, "wave": wave,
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
        return {"pieces": [{"a": p["a"] / self.fps, "b": p["b"] / self.fps, "ids": p["ids"], "hard": p["hard"]}
                           for p in pieces]}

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
            job["seconds"] = cv.render(self.ff, self.video, self.audio, pieces, self.num, self.den, self.total, self.hdr,
                                       out, self.tmp, opts, progress, self.stop.is_set)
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
                     "/preview.mp4": lambda: self.send_video(ed.preview),
                     "/finished.mp4": self.send_finished})

        def send_finished(self):
            name = (parse_qs(urlparse(self.path).query).get("f") or [""])[0]
            if ed.job["state"] == "done" and name == ed.job["file"]:
                return self.send_video(ed.finished / ed.job["file"])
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
