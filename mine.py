"""Mine hooks from real videos: YouTube by keyword, TikTok/Instagram by URL."""
import re
import time
from datetime import datetime, timezone

import yt_dlp

FLAT_OPTS = {
    "quiet": True,
    "no_warnings": True,
    "skip_download": True,
    "extract_flat": True,
    "ignoreerrors": True,
    "socket_timeout": 25,
}

FULL_OPTS = {
    "quiet": True,
    "no_warnings": True,
    "skip_download": True,
    "ignoreerrors": True,
    "socket_timeout": 30,
    "writesubtitles": False,
}


class MineError(Exception):
    pass


def _ydl(opts, cookies_from_browser=None):
    o = dict(opts)
    if cookies_from_browser:
        o["cookiesfrombrowser"] = (cookies_from_browser,)
    return yt_dlp.YoutubeDL(o)


def _age_days(entry):
    ts = entry.get("timestamp")
    if not ts:
        d = entry.get("upload_date")
        if d:
            try:
                ts = datetime.strptime(d, "%Y%m%d").replace(tzinfo=timezone.utc).timestamp()
            except ValueError:
                ts = None
    if not ts:
        return None
    return max((time.time() - ts) / 86400.0, 0.5)


def virality(entry):
    """Views per day, floored by raw views so old monsters still rank."""
    views = entry.get("view_count") or 0
    days = _age_days(entry)
    if not days:
        return views / 365.0
    return views / days


def _first_caption_lines(info, limit=3):
    """Grab the opening spoken lines from auto/manual subs, if cheaply available."""
    subs = (info.get("subtitles") or {}) or (info.get("automatic_captions") or {})
    for lang in ("en", "en-US", "en-orig"):
        tracks = subs.get(lang)
        if not tracks:
            continue
        for t in tracks:
            if t.get("ext") in ("json3", "vtt"):
                return None  # fetching needs an extra request; handled by caller opt-in
    return None


def _norm(entry, platform, query):
    return {
        "platform": platform,
        "query": query,
        "title": (entry.get("title") or "").strip(),
        "description": (entry.get("description") or "").strip()[:600],
        "url": entry.get("webpage_url") or entry.get("url") or "",
        "channel": entry.get("channel") or entry.get("uploader") or "",
        "views": entry.get("view_count") or 0,
        "likes": entry.get("like_count") or 0,
        "comments": entry.get("comment_count") or 0,
        "duration": entry.get("duration") or 0,
        "age_days": _age_days(entry),
        "views_per_day": round(virality(entry)),
    }


def search_youtube(query, limit=25, shorts_only=False, hydrate=10, cookies_from_browser=None):
    """Keyword search. Flat-scan many, then hydrate the best few for descriptions/dates."""
    n = max(limit * 3, 30)
    # YouTube's default ranking buries Shorts, so when we want them we also ask
    # explicitly and merge both result sets.
    terms = [query] + ([f"{query} #shorts"] if shorts_only else [])
    entries = []
    with _ydl(FLAT_OPTS, cookies_from_browser) as y:
        for term in terms:
            res = y.extract_info(f"ytsearch{n}:{term}", download=False) or {}
            entries += [e for e in (res.get("entries") or []) if e]

    rows, seen = [], set()
    for e in entries:
        row = _norm(e, "youtube", query)
        if row["url"] in seen:
            continue
        seen.add(row["url"])
        rows.append(row)
    if shorts_only:
        short = [r for r in rows if not r["duration"] or r["duration"] <= 75]
        # YouTube search surfaces very little short-form in most niches, so lead
        # with the Shorts we found and top up with long-form rather than
        # handing back an almost-empty page.
        rest = [r for r in rows if r not in short]
        rows = short + rest
    rows.sort(key=lambda r: r["views"], reverse=True)
    rows = rows[:limit]

    for r in rows[:hydrate]:
        try:
            with _ydl(FULL_OPTS, cookies_from_browser) as y:
                info = y.extract_info(r["url"], download=False)
            if info:
                r.update(_norm(info, "youtube", query))
        except Exception:
            pass

    rows.sort(key=lambda r: r["views_per_day"], reverse=True)
    return rows


def scrape_urls(urls, limit_per_url=15, cookies_from_browser=None):
    """TikTok / Instagram / any yt-dlp-supported URL: profile, hashtag page or single post.

    TikTok and Instagram usually refuse anonymous listing requests. Pass
    cookies_from_browser ('chrome', 'safari', 'firefox', ...) to use a logged-in session.
    """
    out, errors = [], []
    opts = dict(FLAT_OPTS, playlistend=limit_per_url)
    for url in urls:
        platform = "tiktok" if "tiktok.com" in url else "instagram" if "instagram.com" in url else "web"
        try:
            with _ydl(opts, cookies_from_browser) as y:
                res = y.extract_info(url, download=False)
            if not res:
                raise MineError("no data returned (login/cookies usually required)")
            entries = res.get("entries") if res.get("entries") is not None else [res]
            got = [_norm(e, platform, url) for e in entries if e]
            if not got:
                raise MineError("no videos found (login/cookies usually required)")
            out.extend(got)
        except Exception as exc:
            errors.append({"url": url, "error": str(exc)[:200]})
    out.sort(key=lambda r: r["views_per_day"], reverse=True)
    return out, errors


HOOK_SPLIT = re.compile(r"[.!?\n|—–\-–]| \| ")


def spoken_hook(row):
    """Best guess at the on-screen/opening hook: title, else first line of caption."""
    t = row.get("title") or ""
    if t and not t.lower().startswith("video by"):
        return t.strip()
    desc = row.get("description") or ""
    first = HOOK_SPLIT.split(desc, 1)[0].strip()
    return first or t
