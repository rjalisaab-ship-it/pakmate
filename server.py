#!/usr/bin/env python3
"""PakMate test prototype backend.
Paste a public link -> yt-dlp reads formats -> user picks quality -> download.
Only for content the user owns or has permission/rights to download.
Stdlib only. Run: python3 server.py [port]
"""
import json, os, re, subprocess, sys, threading, time, uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, unquote

ROOT = os.path.dirname(os.path.abspath(__file__))
DL = os.path.join(ROOT, "downloads")
os.makedirs(DL, exist_ok=True)
YTDLP = os.path.expanduser("~/workspace/tools/bin/yt-dlp")
if not os.path.exists(YTDLP):
    YTDLP = "yt-dlp"
JOBS = {}

PLATFORMS = [
    ("youtube", ("youtube.com", "youtu.be", "youtube-nocookie.com")),
    ("facebook", ("facebook.com", "fb.watch", "fb.com")),
    ("tiktok", ("tiktok.com",)),
    ("instagram", ("instagram.com",)),
    ("x / twitter", ("twitter.com", "x.com")),
    ("dailymotion", ("dailymotion.com", "dai.ly")),
    ("vimeo", ("vimeo.com",)),
    ("pinterest", ("pinterest.com", "pin.it")),
]

def detect_platform(url):
    host = (urlparse(url).hostname or "").lower()
    for name, domains in PLATFORMS:
        if any(host == d or host.endswith("." + d) for d in domains):
            return name
    if re.search(r"\.(mp4|webm|mov|mp3|m4a)(\?|$)", url, re.I):
        return "direct file"
    return "other website"

def valid_url(url):
    if not isinstance(url, str) or len(url) > 2048:
        return False, "The link is too long."
    p = urlparse(url.strip())
    if p.scheme not in ("http", "https") or not p.hostname:
        return False, "Paste a valid http/https link."
    host = p.hostname.lower()
    if host in ("localhost", "::1") or host.startswith(("127.", "10.", "192.168.")) or re.match(r"172\.(1[6-9]|2\d|3[01])\.", host):
        return False, "Private/local links are not allowed."
    return True, ""

def fmt_duration(sec):
    if not sec:
        return ""
    sec = int(sec)
    h, m, s = sec // 3600, (sec % 3600) // 60, sec % 60
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"

def yt_args(url, client=None):
    """Cookie-free YouTube args. Datacenter IPs (Railway) get HTTP 403 /
    bot-checks on web/ios/tv clients and when the n-challenge JS cannot
    run. visionos + android_vr worked cookie-free in local tests
    (2026-12-25); Deno in the Docker image solves the JS challenge."""
    args = ["--js-runtimes", "deno,node", "--retries", "3",
            "--fragment-retries", "3", "--socket-timeout", "30"]
    if detect_platform(url) == "youtube":
        args += ["--extractor-args",
                 f"youtube:player_client={client or 'default,visionos,android_vr'}"]
    return args

def get_info(url):
    cmd = [YTDLP, "--no-playlist", "--dump-single-json", "--no-warnings",
           *yt_args(url), url]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        err = (r.stderr or r.stdout or "The link could not be opened.").strip().splitlines()
        raise RuntimeError(err[-1][:300] if err else "The link could not be opened.")
    d = json.loads(r.stdout)
    heights = sorted({f["height"] for f in d.get("formats", [])
                      if f.get("height") and f.get("vcodec") not in (None, "none")}, reverse=True)
    choices = [{"id": "best", "label": "Best quality (MP4)", "kind": "video"}]
    for h in heights:
        if h <= 2160:
            choices.append({"id": f"h{h}", "label": f"{h}p (MP4)", "kind": "video"})
    dur = d.get("duration") or 0
    for kbps in (128, 192, 320):
        size = f" (~{kbps * dur / 8 / 1024:.1f} MB)" if dur else ""
        choices.append({"id": f"mp3-{kbps}",
                        "label": f"Audio MP3 — {kbps} kbps{size}",
                        "kind": "audio", "kbps": kbps})
    return {
        "title": d.get("title") or "Video",
        "thumbnail": d.get("thumbnail") or "",
        "duration": fmt_duration(d.get("duration")),
        "uploader": d.get("uploader") or d.get("channel") or "",
        "platform": detect_platform(url),
        "no_watermark": detect_platform(url) == "tiktok",
        "extractor": d.get("extractor_key") or "",
        "choices": choices,
    }

def selector(choice):
    # Prefer H.264 mp4 (not av01: slow/no phone support) and HLS audio,
    # which avoids the https-format 403 seen on Railway.
    if choice == "best":
        return ("bv*[vcodec^=avc1][ext=mp4]+ba[ext=m4a]/"
                "bv*[ext=mp4]+ba[ext=m4a]/bv*+ba/b")
    if choice == "mp3" or re.fullmatch(r"mp3-(128|192|320)", choice or ""):
        return "ba[protocol^=m3u8]/ba[ext=m4a]/ba/b"
    m = re.fullmatch(r"h(\d{3,4})", choice or "")
    if m:
        h = m.group(1)
        return (f"bv*[height<={h}][vcodec^=avc1][ext=mp4]+ba[ext=m4a]/"
                f"bv*[height<={h}][ext=mp4]+ba[ext=m4a]/"
                f"bv*[height<={h}]+ba/b[height<={h}]/b")
    return None

def run_job(job_id, url, choice):
    job = JOBS[job_id]
    sel = selector(choice)
    if not sel:
        job.update(status="error", error="Invalid quality choice.")
        return
    before = set(os.listdir(DL))
    cmd = [YTDLP, "--no-playlist", "--no-warnings", "--newline",
           "--max-filesize", "500M", "-f", sel,
           "-o", os.path.join(DL, "%(title).70s-%(id)s.%(ext)s")]
    m = re.fullmatch(r"mp3-(128|192|320)", choice or "")
    if choice == "mp3" or m:
        cmd += ["-x", "--audio-format", "mp3",
                "--audio-quality", f"{m.group(1)}K" if m else "192K"]
    else:
        cmd += ["--merge-output-format", "mp4"]
    if detect_platform(url) == "tiktok" and not (choice or "").startswith("mp3"):
        # yt-dlp's TikTok extractor normally returns the clean (no-watermark)
        # stream; explicitly prefer formats not marked as watermarked.
        cmd[cmd.index("-f") + 1] = (
            "bv*[ext=mp4][format_note!*=watermark]+ba[ext=m4a]/"
            "bv*[format_note!*=watermark]+ba/b[format_note!*=watermark]/"
            + sel)
    # Cookie-free fallback chain for YouTube 403/bot-checks on server IPs.
    attempts = [[]]
    if detect_platform(url) == "youtube":
        attempts = [[*yt_args(url, c)] for c in
                    ("default,visionos,android_vr", "visionos", "android_vr")]
        attempts.append([*yt_args(url, "visionos"), "--impersonate", "chrome"])
    else:
        attempts = [yt_args(url)]
    try:
        job["status"] = "downloading"
        last = ""
        errors = []
        for extra in attempts:
            for f in os.listdir(DL):  # clear partials from failed attempt
                if f not in before:
                    try: os.remove(os.path.join(DL, f))
                    except OSError: pass
            job["progress"] = 0
            p = subprocess.Popen(cmd + extra + [url], stdout=subprocess.PIPE,
                                 stderr=subprocess.STDOUT, text=True)
            for line in p.stdout:
                last = line.strip()
                m = re.search(r"\[download\]\s+([\d.]+)%", line)
                if m:
                    job["progress"] = float(m.group(1))
            p.wait(timeout=900)
            if p.returncode == 0:
                break
            errors.append(last)
            print(f"attempt failed: {last[:200]}", flush=True)
        if p.returncode != 0:
            real = [e for e in errors if "Impersonate target" not in e]
            last = real[0] if real else last
            if "403" in last or "not a bot" in last or "Sign in" in last:
                last = ("This site blocked the server download. "
                        "Please try again later or another link.")
            job.update(status="error", error=(last or "Download failed.")[:300])
            return
        new = [f for f in os.listdir(DL) if f not in before and not f.endswith((".part", ".ytdl"))]
        if not new:
            job.update(status="error", error="File not found, please try again.")
            return
        f = max(new, key=lambda x: os.path.getmtime(os.path.join(DL, x)))
        job.update(status="done", progress=100, file=f,
                   size=os.path.getsize(os.path.join(DL, f)))
    except Exception as e:
        job.update(status="error", error=str(e)[:300])

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send_json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def read_json(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}")

    def do_POST(self):
        try:
            data = self.read_json()
            url = (data.get("url") or "").strip()
            ok, msg = valid_url(url)
            if not ok:
                return self.send_json({"error": msg}, 400)
            if self.path == "/api/info":
                return self.send_json(get_info(url))
            if self.path == "/api/download":
                job_id = uuid.uuid4().hex[:12]
                JOBS[job_id] = {"status": "starting", "progress": 0, "created": time.time()}
                threading.Thread(target=run_job, args=(job_id, url, data.get("choice", "best")),
                                 daemon=True).start()
                return self.send_json({"job": job_id})
            return self.send_json({"error": "Not found"}, 404)
        except subprocess.TimeoutExpired:
            return self.send_json({"error": "The link took too long to open. Please try again."}, 504)
        except Exception as e:
            return self.send_json({"error": str(e)[:300]}, 500)

    def do_HEAD(self):
        parsed = urlparse(self.path)
        size = 0
        if parsed.path.startswith("/files/"):
            p = os.path.join(DL, os.path.basename(unquote(parsed.path[7:])))
            if not os.path.isfile(p):
                return self.send_json({"error": "File not found."}, 404)
            size = os.path.getsize(p)
        self.send_response(200)
        self.send_header("Content-Length", str(size))
        self.end_headers()

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == "/api/job":
            job = JOBS.get((parse_qs(parsed.query).get("id") or [""])[0])
            if not job:
                return self.send_json({"error": "Job not found."}, 404)
            out = dict(job)
            if job.get("file"):
                out["download_url"] = "/files/" + job["file"]
            return self.send_json(out)
        if parsed.path == "/api/health":
            return self.send_json({"ok": True, "app": "PakMate test"})
        if parsed.path.startswith("/files/"):
            name = os.path.basename(unquote(parsed.path[7:]))
            path = os.path.join(DL, name)
            if not os.path.isfile(path):
                return self.send_json({"error": "File not found."}, 404)
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Disposition", f'attachment; filename="{name}"')
            self.send_header("Content-Length", str(os.path.getsize(path)))
            self.end_headers()
            with open(path, "rb") as fh:
                while chunk := fh.read(1 << 20):
                    self.wfile.write(chunk)
            return
        # static
        name = "index.html" if parsed.path in ("/", "") else os.path.basename(unquote(parsed.path))
        path = os.path.join(ROOT, name)
        types = {".html": "text/html; charset=utf-8", ".svg": "image/svg+xml",
                 ".json": "application/json", ".js": "text/javascript",
                 ".png": "image/png", ".css": "text/css"}
        ext = os.path.splitext(name)[1]
        if ext not in types or not os.path.isfile(path):
            return self.send_json({"error": "Not found"}, 404)
        body = open(path, "rb").read()
        self.send_response(200)
        self.send_header("Content-Type", types[ext])
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else int(os.environ.get("PORT", "7860"))
    print(f"PakMate test: http://0.0.0.0:{port}")
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
