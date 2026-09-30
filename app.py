#!/usr/bin/env python3
"""Clipmine: transcribe videos and mine hooks from them. Run:  .venv/bin/python app.py"""
import csv
import hmac
import io
import json
import os
import queue
import shutil
import time
import threading
import traceback
import uuid
import webbrowser
from pathlib import Path

from flask import Flask, Response, jsonify, request, send_from_directory

import core
import hooks as hookgen
import mine

HERE = Path(__file__).resolve().parent

# Secrets (APP_PASSWORD, ANTHROPIC_API_KEY) live in .env next to this file so the
# LaunchAgent doesn't need them. Real environment variables win.
_env = HERE / ".env"
if _env.exists():
    for _line in _env.read_text().splitlines():
        _k, _sep, _v = _line.partition("=")
        if _sep and not _line.lstrip().startswith("#"):
            os.environ.setdefault(_k.strip(), _v.strip().strip("'\""))
app = Flask(__name__, static_folder=None)


# Optional password gate for when the app is exposed publicly (Tailscale Funnel/Vercel).
# Unset APP_PASSWORD = open, as before. Any username works.
@app.before_request
def _require_password():
    pw = os.environ.get("APP_PASSWORD")
    if not pw:
        return None
    auth = request.authorization
    if auth and hmac.compare_digest(auth.password or "", pw):
        return None
    return Response("Password required", 401, {"WWW-Authenticate": 'Basic realm="app"'})

JOBS = {}          # id -> {"q": Queue, "segments": [...], "done": bool}
MAX_JOBS = 20      # transcripts are kept for download; drop the oldest beyond this
DOWNLOADS = HERE / "downloads"
KEEP_FILES_HOURS = 24
JOBS_LOCK = threading.Lock()
# Only one transcription at a time: the models are CPU-bound and memory-hungry.
RUN_LOCK = threading.Lock()


def sweep_downloads():
    """Downloaded media is the user's to keep, but not forever in our folder."""
    cutoff = time.time() - KEEP_FILES_HOURS * 3600
    if not DOWNLOADS.exists():
        return
    for p in DOWNLOADS.iterdir():
        try:
            if p.stat().st_mtime < cutoff:
                shutil.rmtree(p) if p.is_dir() else p.unlink()
        except OSError:
            pass


@app.get("/")
def index():
    return send_from_directory(HERE / "static", "index.html")


@app.get("/static/<path:name>")
def static_files(name):
    return send_from_directory(HERE / "static", name)


@app.post("/api/probe")
def api_probe():
    """Look up title/duration so the UI can show what's about to be transcribed."""
    data = request.get_json(force=True)
    url = (data.get("url") or "").strip()
    if not url:
        return jsonify(error="Paste a video link first."), 400
    try:
        return jsonify(core.probe(url, data.get("cookies_from_browser") or None))
    except core.TranscribeError as e:
        return jsonify(error=str(e)), 400


@app.post("/api/start")
def api_start():
    data = request.get_json(force=True)
    url = (data.get("url") or "").strip()
    if not url:
        return jsonify(error="Paste a video link first."), 400
    try:
        start, end = core.resolve_range(
            data.get("range_mode", "whole"),
            start=data.get("start"), end=data.get("end"), duration=data.get("duration"))
    except core.TranscribeError as e:
        return jsonify(error=str(e)), 400

    mode = data.get("mode", "transcript")
    fmt = data.get("format", "mp4")
    quality = data.get("quality", 1080)
    if mode == "download":
        if fmt not in core.MEDIA_FORMATS:
            return jsonify(error=f"Unknown format {fmt}."), 400
        try:
            if int(quality) not in core.QUALITIES:
                raise ValueError
        except (TypeError, ValueError):
            return jsonify(error="Pick a quality of 480, 720, or 1080."), 400
    model = core.MODELS.get(data.get("accuracy", "best"), "large-v3")
    job_id = uuid.uuid4().hex
    q = queue.Queue()
    with JOBS_LOCK:
        JOBS[job_id] = {"q": q, "segments": [], "done": False, "file": None}
        for stale in [k for k, v in list(JOBS.items())[:-MAX_JOBS] if v["done"]]:
            JOBS.pop(stale, None)

    def emit(**payload):
        q.put(payload)

    def work():
        try:
            if mode == "download":
                sweep_downloads()
                path = core.download_media(
                    url, fmt, DOWNLOADS, start=start, end=end, quality=quality,
                    cookies_from_browser=(data.get("cookies_from_browser") or None),
                    on_event=lambda **kw: emit(**kw))
                with JOBS_LOCK:
                    JOBS[job_id]["file"] = str(path)
                # core may keep the source container when a remux isn't possible,
                # so report what the file really is rather than what was asked for.
                emit(stage="file", name=path.name,
                     format=(path.suffix.lstrip(".").lower() or fmt),
                     size_mb=round(path.stat().st_size / 1e6, 1),
                     height=(core.video_height(path) if fmt != "mp3" else None),
                     asked=int(quality) if fmt != "mp3" else None,
                     url=f"/api/file/{job_id}")
                return

            if RUN_LOCK.locked():
                emit(stage="status", message="Waiting for the current transcription to finish…")
            with RUN_LOCK:
                segments, _ = core.transcribe(
                    url, start=start, end=end, model=model,
                    lang=(data.get("lang") or None),
                    translate=bool(data.get("translate")),
                    cookies_from_browser=(data.get("cookies_from_browser") or None),
                    on_event=lambda **kw: emit(**kw))
            with JOBS_LOCK:
                JOBS[job_id]["segments"] = segments
            emit(stage="done", count=len(segments),
                 words=sum(len(s["text"].split()) for s in segments))
        except core.TranscribeError as e:
            emit(stage="error", message=str(e))
        except Exception:
            traceback.print_exc()
            emit(stage="error", message="Something went wrong. Check the terminal for details.")
        finally:
            with JOBS_LOCK:
                JOBS[job_id]["done"] = True
            q.put(None)

    threading.Thread(target=work, daemon=True).start()
    return jsonify(job_id=job_id)


@app.get("/api/stream/<job_id>")
def api_stream(job_id):
    with JOBS_LOCK:
        job = JOBS.get(job_id)
    if not job:
        return jsonify(error="No such job."), 404

    def gen():
        while True:
            item = job["q"].get()
            if item is None:
                # The sentinel is consumed by whoever reads it, so put it back:
                # EventSource reconnects on its own, and a second reader landing
                # on a finished job would otherwise block on an empty queue for
                # the life of the process, holding a request thread with it.
                job["q"].put(None)
                break
            yield f"data: {json.dumps(item)}\n\n"

    return Response(gen(), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/api/file/<job_id>")
def api_file(job_id):
    with JOBS_LOCK:
        job = JOBS.get(job_id)
    if not job or not job.get("file"):
        return jsonify(error="That file is no longer available."), 404
    path = Path(job["file"])
    if not path.exists():
        return jsonify(error="That file has been cleaned up. Download it again."), 404
    return send_from_directory(path.parent, path.name, as_attachment=True)


@app.get("/api/download/<job_id>.<fmt>")
def api_download(job_id, fmt):
    with JOBS_LOCK:
        job = JOBS.get(job_id)
    if not job or not job["segments"]:
        return jsonify(error="Nothing to download."), 404
    segs = job["segments"]
    if fmt == "srt":
        body, mime = core.to_srt(segs), "text/plain"
    elif fmt == "txt":
        body, mime = " ".join(s["text"] for s in segs), "text/plain"
    elif fmt == "stamped":
        body = "\n".join(f"[{core.fmt_ts(s['start'])}] {s['text']}" for s in segs)
        mime, fmt = "text/plain", "txt"
    else:
        return jsonify(error="Unknown format."), 400
    return Response(body, mimetype=mime, headers={
        "Content-Disposition": f'attachment; filename="transcript.{fmt}"'})


# ---------- hooks (formerly Hookmine) ----------

LAST = {"mined": [], "hooks": []}


@app.post("/api/mine")
def api_mine():
    d = request.get_json(force=True)
    topic = (d.get("topic") or "").strip()
    urls = [u.strip() for u in (d.get("urls") or "").splitlines() if u.strip()]
    cookies = (d.get("cookies_from_browser") or "").strip() or None
    limit = int(d.get("limit") or 25)

    rows, errors = [], []
    if topic:
        try:
            rows += mine.search_youtube(
                topic, limit=limit, shorts_only=bool(d.get("shorts_only")),
                cookies_from_browser=cookies,
            )
        except Exception as exc:
            errors.append({"url": f"youtube:{topic}", "error": str(exc)[:200]})
    if urls:
        more, errs = mine.scrape_urls(urls, cookies_from_browser=cookies)
        rows += more
        errors += errs

    rows.sort(key=lambda r: r["views_per_day"], reverse=True)
    LAST["mined"] = rows
    return jsonify({"mined": rows, "errors": errors})


@app.post("/api/generate")
def api_generate():
    d = request.get_json(force=True)
    mined = d.get("mined") or LAST["mined"]
    try:
        out = hookgen.generate(
            topic=(d.get("topic") or "").strip(),
            mined=mined,
            count=int(d.get("count") or 30),
            tone=(d.get("tone") or "").strip(),
            platform_target=(d.get("platform_target") or "tiktok/reels/shorts"),
        )
    except Exception as exc:
        return jsonify({"error": str(exc)[:300]}), 400
    LAST["hooks"] = out
    return jsonify({"hooks": out})


@app.post("/api/patterns")
def api_patterns():
    d = request.get_json(force=True)
    try:
        return jsonify({"patterns": hookgen.patterns(d.get("mined") or LAST["mined"])})
    except Exception as exc:
        return jsonify({"error": str(exc)[:300]}), 400


@app.get("/api/export.csv")
def api_export():
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["hook", "angle", "why", "inspired_by"])
    for h in LAST["hooks"]:
        w.writerow([h.get("hook", ""), h.get("angle", ""), h.get("why", ""), h.get("inspired_by", "")])
    return buf.getvalue(), 200, {
        "Content-Type": "text/csv",
        "Content-Disposition": 'attachment; filename="hooks.csv"',
    }



if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=5005)
    ap.add_argument("--host", default="127.0.0.1",
                    help="0.0.0.0 exposes it to your local network (phone, iPad)")
    ap.add_argument("--no-browser", action="store_true",
                    help="don't open a browser tab (used when running at login)")
    opts = ap.parse_args()

    url = f"http://127.0.0.1:{opts.port}"
    print(f"\n  Clipmine running at {url}")
    if opts.host == "0.0.0.0":
        import socket
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("8.8.8.8", 80))
            print(f"  On your network:      http://{s.getsockname()[0]}:{opts.port}")
        except OSError:
            pass
        finally:
            s.close()
    print()
    if not opts.no_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    app.run(host=opts.host, port=opts.port, threaded=True, debug=False)
