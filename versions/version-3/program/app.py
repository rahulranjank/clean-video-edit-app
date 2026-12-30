"""Clean Video, the app: one window to choose a video, edit it and get the finished file.

It runs only on this computer. The window is Chrome or Edge without the address bar."""
import gc, json, os, re, secrets, shutil, subprocess, tempfile, threading, time, traceback, urllib.request, webbrowser
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

import clean_video as cv
import delete_old_videos as old
import editor

RAW, WORK, DONE = cv.TOOL / "raw-videos", cv.TOOL / "editor-files", cv.TOOL / "finished-videos"
RUNNING = WORK / "app-running.json"
CLOSE_AFTER = 20                     # seconds without an open window before the app closes itself


class App:
    def __init__(self):
        self.key, self.lock = secrets.token_urlsafe(16), threading.Lock()
        self.ed, self.tmp = None, None
        self.prep = {"state": "idle", "name": "", "step": "", "part": 0.0, "error": ""}
        self.windows, self.last_seen, self.uploads = 0, time.time() + 40, 0

    def busy(self):
        return bool(self.prep["state"] == "working" or self.uploads or (self.ed and self.ed.job["state"] == "working"))

    # ---- the list of videos ----
    def raw(self, name):
        p = RAW / name
        if Path(name).name != name or not p.is_file() or p.suffix.lower() not in old.VIDEOS:
            raise ValueError("That video is not in the list any more.")
        return p

    def results(self, stem):
        return [p for p in old.files(DONE) if re.fullmatch(re.escape(stem) + r"_clean(?:_v\d+)?\.mp4", p.name)]

    def helpers(self, p):
        start = f"{p.stem}_{p.stat().st_size}_"
        found = [h for h in old.files(WORK) if h.name.startswith(start)]
        return found + [h for h in old.files(RAW) if (m := old.HELPER.match(h.name)) and m.group(1) == p.stem]

    def videos(self):
        rows = []
        for p in old.files(RAW):
            if p.suffix.lower() in old.VIDEOS:
                st = p.stat()
                made = sorted(self.results(p.stem), key=lambda x: x.stat().st_mtime, reverse=True)
                rows.append({"name": p.name, "size": st.st_size, "time": st.st_ctime, "started":
                             (WORK / f"{p.stem}_{st.st_size}_edit.json").exists(),
                             "finished": [{"name": m.name, "size": m.stat().st_size} for m in made]})
        return sorted(rows, key=lambda r: r["time"], reverse=True)

    def thumb(self, name):
        p = self.raw(name)
        out = WORK / f"{p.stem}_{p.stat().st_size}_thumb.jpg"
        if not out.exists():
            ff = cv.find_ffmpeg()
            hdr = cv.probe(ff, p)[3]
            f = ["scale=240:240:force_original_aspect_ratio=increase:force_divisible_by=2,setsar=1"] + (cv.tone_map(hdr) if hdr else [])
            f.append("scale=out_range=pc,format=yuvj420p")
            part = WORK / f"{secrets.token_hex(6)}.part.jpg"
            subprocess.run([ff, "-y", "-v", "error", "-ss", "0.8", "-i", str(p), "-frames:v", "1", "-vf", ",".join(f),
                            "-q:v", "4", str(part)], check=True)
            os.replace(part, out)
        return out

    # ---- opening one video ----
    def open(self, name):
        p = self.raw(name)
        with self.lock:
            if self.ed and self.ed.video == p:
                return
            if self.busy():
                raise ValueError("Another video is still being worked on. Wait until it is finished.")
            self.prep = {"state": "working", "name": name, "step": "sound", "part": 0.0, "error": ""}
        threading.Thread(target=self.prepare, args=(p, self.prep), daemon=True).start()

    def prepare(self, p, state):
        try:
            self.drop()
            tmp = tempfile.mkdtemp(prefix="clean-video-")
            self.tmp = tmp

            def say(step, part=0.0):
                state.update(step=step, part=part)
            info = cv.prepare(p, tmp, say=say)
            ed = editor.Editor(dict(info, app=True, key=self.key))
            self.ed = ed
            threading.Thread(target=ed.make_preview, daemon=True).start()
            state["state"] = "ready"
        except BaseException as exc:
            traceback.print_exc()
            text = str(exc) or type(exc).__name__
            if isinstance(exc, MemoryError) or "alloc" in text.lower():
                text = "Not enough memory. Close other apps and try again."
            elif state["step"] == "model":
                text = "The speech model could not be loaded. The first time, it needs the internet. (" + text[:200] + ")"
            state.update(state="failed", error=text[:400])

    def drop(self):
        if self.ed:
            self.ed.close()
        self.ed = None
        if self.tmp:
            shutil.rmtree(self.tmp, ignore_errors=True)
            self.tmp = None
        gc.collect()

    def delete(self, name):
        p = self.raw(name)
        if self.busy():
            raise ValueError("Wait until the video that is being worked on is finished.")
        if self.ed and self.ed.video == p:
            self.drop()
            self.prep = dict(self.prep, state="idle")
        self.remove(self.results(p.stem) + self.helpers(p) + [p], False)

    def remove(self, files, for_good):
        left = []
        for f in files:
            try:
                f.unlink() if for_good else old.recycle(f)
            except OSError:
                pass
            if f.exists():
                left.append(f.name)
        if left:
            raise ValueError("Windows is still using: " + ", ".join(left) + ". Close it and try again.")

    def everything(self):
        """All recordings, finished videos and helper files. Nothing else in the folder."""
        raw = [p for p in old.files(RAW) if p.suffix.lower() in old.VIDEOS]
        done = [p for p in old.files(DONE) if re.search(r"_clean(?:_v\d+)?(?:\.unfinished)?\.mp4$", p.name)]
        extra = [p for p in old.files(RAW) if old.HELPER.match(p.name)] + [p for p in old.files(WORK) if old.PREVIEW.match(p.name)]
        return raw, done, extra

    def fresh(self, how):
        if how not in ("bin", "good"):
            raise ValueError("Nothing was deleted.")
        if self.busy():
            raise ValueError("Wait until the video that is being worked on is finished.")
        self.drop()
        self.prep = dict(self.prep, state="idle")
        raw, done, extra = self.everything()
        self.remove(extra + done + raw, how == "good")

    def status(self):
        s = dict(self.prep)
        if s["step"] == "model" and s["state"] == "working":
            s["bytes"] = model_bytes()
        return s


def model_bytes():
    """How much of the speech model is on the disk."""
    try:
        from huggingface_hub.constants import HF_HUB_CACHE
        model = Path(HF_HUB_CACHE) / ("models--" + cv.MODEL.replace("/", "--"))
        return sum(p.stat().st_size for d in ("blobs", "snapshots") for p in (model / d).rglob("*")
                   if p.is_file() and not p.is_symlink())
    except Exception:
        return 0


class Current:
    """Whatever video is open now, for the editor's own page handler."""
    def __init__(self, app):
        object.__setattr__(self, "app_", app)

    def __getattr__(self, k):
        if k == "key":
            return self.app_.key
        if self.app_.ed is None:
            raise ValueError("No video is open. Go back to the list.")
        return getattr(self.app_.ed, k)

    def __setattr__(self, k, v):
        setattr(self.app_.ed, k, v)


def handler(app):
    class H(editor.handler(Current(app))):
        def query(self, k):
            return (parse_qs(urlparse(self.path).query).get(k) or [""])[0]

        def go(self, routes):
            page = lambda name: lambda: self.reply(200, (cv.PROGRAM / name).read_bytes(), "text/html")
            if self.command == "GET":
                mine = {"/": page("home.html"), "/edit": page("editor.html") if app.ed else self.to_home,
                        "/videos": lambda: self.reply(200, {"videos": app.videos(), "open": app.prep, "all": [
                            {"n": len(g), "size": sum(p.stat().st_size for p in g)} for g in app.everything()]}),
                        "/prepare": lambda: self.reply(200, app.status()), "/alive": self.alive,
                        "/fonts.css": lambda: self.reply(200, "".join(re.findall(r"@font-face\{[^}]*\}", (
                            cv.PROGRAM / "editor.html").read_text(encoding="utf-8"))).encode(), "text/css"),
                        "/thumb": self.thumb,
                        "/get": self.get_finished}
            else:
                def done(f):
                    def run():
                        try:
                            f(self.query("v"))
                        except ValueError as exc:
                            return self.reply(409, {"error": str(exc)})
                        self.reply(200, {})
                    return run

                def folder():
                    if os.name == "nt":
                        os.startfile(DONE)
                    self.reply(200, {"folder": str(DONE)})
                mine = {"/open": done(app.open), "/delete": done(app.delete), "/fresh": done(app.fresh), "/folder": folder}
            super().go({**routes, **mine})

        def to_home(self):
            self.send_response(302)
            self.send_header("Location", "/?k=" + quote(app.key))
            self.send_header("Content-Length", "0")
            self.end_headers()

        def thumb(self):
            try:
                picture = app.thumb(self.query("v")).read_bytes()
            except (Exception, SystemExit):
                return self.reply(404, {"error": "no picture"})
            self.reply(200, picture, "image/jpeg")

        def get_finished(self):
            name = self.query("f")
            if name not in [p.name for p in old.files(DONE)]:
                return self.reply(404, {"error": "That file is not there any more."})
            self.send_video(DONE / name)

        def alive(self):
            """Stays open as long as the window is open, so the app knows when to close."""
            self.close_connection = True
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            with app.lock:
                app.windows += 1
            try:
                while True:
                    self.wfile.write(b": here\n\n")
                    self.wfile.flush()
                    time.sleep(3)
            finally:
                with app.lock:
                    app.windows -= 1
                    app.last_seen = time.time()

        def do_PUT(self):
            """A new recording, copied into raw-videos."""
            if not self.allowed():
                self.close_connection = True
                return self.reply(403, {"error": "Open the app from its icon."})
            size = int(self.headers.get("Content-Length") or 0)
            name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", self.query("v")).strip(" .")
            stem, ext = Path(name).stem.strip(" ."), Path(name).suffix
            problem = ("This is not a video file." if ext.lower() not in old.VIDEOS or not stem else
                       "This file is empty." if not size else
                       "There is not enough space on this disk." if shutil.disk_usage(RAW).free < size * 1.3 + 5e8 else "")
            if problem:
                self.close_connection = True
                return self.reply(409, {"error": problem})
            n, target = 1, RAW / (stem + ext)
            while target.exists() and target.stat().st_size != size:
                n += 1
                target = RAW / f"{stem}_{n}{ext}"
            part = RAW / f"{secrets.token_hex(6)}.part"
            with app.lock:
                app.uploads += 1
            try:
                left = size
                with part.open("wb") as f:
                    while left:
                        chunk = self.rfile.read(min(1 << 20, left))
                        if not chunk:
                            raise ConnectionError("The copy was stopped.")
                        f.write(chunk)
                        left -= len(chunk)
                if target.exists():                 # the same recording again
                    part.unlink()
                else:
                    try:
                        cv.probe(cv.find_ffmpeg(), part)
                    except (Exception, SystemExit):
                        return self.reply(409, {"error": "This file can't be used. It needs both a picture and a sound."})
                    os.replace(part, target)
                self.reply(200, {"name": target.name})
            except ConnectionError:
                self.close_connection = True
            finally:
                part.unlink(missing_ok=True)
                with app.lock:
                    app.uploads -= 1
    return H


def show(link):
    """Open the page as an app window."""
    env = os.environ
    for base, rest in ((b, r) for r in (r"Google\Chrome\Application\chrome.exe", r"Microsoft\Edge\Application\msedge.exe")
                       for b in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA")):
        exe = Path(env.get(base, "")) / rest
        if env.get(base) and exe.is_file():
            subprocess.Popen([str(exe), "--app=" + link, "--window-size=1400,860"])
            return
    webbrowser.open(link)


def already_open():
    """The link of an app that is running already, if there is one."""
    try:
        link = json.loads(RUNNING.read_text())["link"]
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(link.replace("/?k=", "/prepare?k="), timeout=2) as r:
            return link if r.status == 200 else None
    except Exception:
        return None


def main():
    for d in (RAW, WORK, DONE):
        d.mkdir(exist_ok=True)
    quiet = os.environ.get("CLEAN_VIDEO_NO_BROWSER")
    link = already_open()
    if link:
        return None if quiet else show(link)
    for p in RAW.glob("*.part"):                    # a copy that was cut off last time
        p.unlink(missing_ok=True)
    app = App()
    server = ThreadingHTTPServer(("127.0.0.1", int(os.environ.get("CLEAN_VIDEO_PORT", 0))), handler(app))
    server.daemon_threads = True
    link = f"http://127.0.0.1:{server.server_address[1]}/?k={app.key}"
    RUNNING.write_text(json.dumps({"link": link}))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print("Clean Video is running:", link, flush=True)
    if not quiet:
        show(link)
    while app.windows or app.busy() or time.time() - app.last_seen < CLOSE_AFTER:
        if app.windows or app.busy():
            app.last_seen = max(app.last_seen, time.time())
        time.sleep(1)
    server.shutdown()
    app.drop()
    RUNNING.unlink(missing_ok=True)
    print("Closed.")


if __name__ == "__main__":
    main()
