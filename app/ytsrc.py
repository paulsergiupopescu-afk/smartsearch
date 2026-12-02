"""YouTube as an optional Smart Search source (yt-dlp). Off unless YOUTUBE=1 and yt-dlp is importable
(pip install yt-dlp, or put a copy in /app/vendor).

Search runs here (yt-dlp flat search; no ffmpeg needed). Downloads are done by a worker YOU run on the host
(yt-dlp + ffmpeg): Get writes a job to DATA/yt-queue/<id>.json, the worker writes progress to
DATA/yt-status/<id>.json and saves the file wherever you like. Cancel = DATA/yt-cancel/<id>. See README.
Refs: "y:" + json {"id", "url", "title", "kind"}."""
import json, os, re, sys, threading, time, uuid

sys.path.insert(0, "/app/vendor")
try:
    if os.environ.get("YOUTUBE", "").strip().lower() not in ("1", "true", "yes", "on"):
        raise ImportError("YOUTUBE is off")
    import yt_dlp
    ENABLED = True
except Exception:                       # vendored copy missing -> the source just reports "off"
    yt_dlp = None
    ENABLED = False

E = None                                # engine module (set by bind)
DATA = os.environ.get("DATA_DIR", "/data")
QDIR, SDIR, CDIR = (os.path.join(DATA, d) for d in ("yt-queue", "yt-status", "yt-cancel"))
for _d in (QDIR, SDIR, CDIR):
    os.makedirs(_d, exist_ok=True)
VIDEO_CATS = ("movies", "tv", "anime", "sports", "other", "all")


def bind(engine):
    global E
    E = engine


def _flat(query, n):
    opts = {"quiet": True, "no_warnings": True, "extract_flat": "in_playlist", "skip_download": True, "noplaylist": True}
    with yt_dlp.YoutubeDL(opts) as y:
        r = y.extract_info(f"ytsearch{n}:{query}", download=False) or {}
    return [e for e in (r.get("entries") or []) if e and e.get("id")]


def _url_info(url):
    """a pasted YouTube link (video or playlist)"""
    opts = {"quiet": True, "no_warnings": True, "extract_flat": "in_playlist", "skip_download": True}
    with yt_dlp.YoutubeDL(opts) as y:
        return y.extract_info(url, download=False) or {}


def fmt_dur(s):
    s = int(s or 0)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def search(q, cat, vhs=False, job=None):
    if not ENABLED:
        return []
    m = re.search(r"https?://(?:www\.|m\.)?(?:youtube\.com|youtu\.be)/\S+", q)
    ents = []
    if m:                                               # a link: that video, or every video of the playlist
        info = _url_info(m.group(0))
        if info.get("entries"):
            pl = info.get("title") or "YouTube playlist"
            ents = [dict(e, _pl=pl, _pli=i + 1) for i, e in enumerate(info["entries"]) if e]
            ents.insert(0, {"id": info.get("id"), "title": pl, "url": m.group(0), "_playlist": len(ents),
                            "channel": info.get("channel") or info.get("uploader"), "duration": sum(int(e.get("duration") or 0) for e in ents)})
        else:
            ents = [info]
    else:
        terms = [q + " vhs", q + " vhs rip"] if vhs else [q]
        if cat == "movies" and not vhs:
            terms.append(q + " full movie")
        seen = set()
        for t in terms:
            for e in _flat(t, 25 if t == terms[0] else 15):
                if e["id"] not in seen:
                    seen.add(e["id"]); ents.append(e)
    out = []
    for i, e in enumerate(ents):
        title = e.get("title") or ""
        if not title or title in ("[Private video]", "[Deleted video]"):
            continue
        info = E.parse_release(title)
        dur = int(e.get("duration") or 0)
        tags = [t for t in info["tags"]]
        if e.get("_playlist"):
            tags.insert(0, {"t": f"Playlist · {e['_playlist']} videos", "c": "q"})
        if dur >= 3600 or (cat == "movies" and dur >= 60 * 60):
            tags.append({"t": "Full length", "c": "g"})
        if re.search(r"\bvhs\b", title, re.I):
            tags.append({"t": "VHS", "c": "q"})
        url = e.get("url") if e.get("_playlist") else f"https://www.youtube.com/watch?v={e['id']}"
        gcat = cat if cat != "all" else ("movies" if dur >= 50 * 60 else "other")
        out.append({
            "src": "yt", "title": title, "clean": info["clean"], "year": info.get("year"),
            "season": info.get("season"), "episode": info.get("episode"), "path": e.get("channel") or "",
            "user": e.get("channel") or e.get("uploader") or "", "channel": e.get("channel") or e.get("uploader") or "",
            "duration": dur, "dur": fmt_dur(dur) if dur else "", "views": int(e.get("view_count") or 0),
            "tags": tags, "size": 0, "files": e.get("_playlist") or 1, "slot": True, "speed": 0, "queue": 0, "locked": False,
            "cat": gcat, "route": gcat, "sport": None, "single": not e.get("_playlist"), "yt_rank": i,
            "url": url, "thumb": f"https://i.ytimg.com/vi/{e['id']}/mqdefault.jpg" if not e.get("_playlist") else None,
            "rel": 1.0 if m else E.relevance(q, title + " " + (e.get("channel") or "")) * (0.6 if (cat in ("movies",) and 0 < dur < 40 * 60) or (cat == "tv" and 0 < dur < 12 * 60) else 1.0),
            "ref": "y:" + json.dumps({"id": e["id"], "url": url, "title": title, "playlist": bool(e.get("_playlist")),
                                      "n": e.get("_playlist") or 1}),
        })
    return out


def health(it):
    v = it.get("views") or 0
    import math
    return min(1.0, 0.35 + 0.1 * math.log10(v + 1))


def parse_ref(ref):
    return json.loads(ref[2:])


def _safe(s):
    s = re.sub(r'[\\/:*?"<>|\x00-\x1f]', " ", s or "YouTube video")
    return re.sub(r"\s+", " ", s).strip()[:150].rstrip(". ") or "YouTube video"


def detail(val):
    n = val.get("n") or 1
    return {"kind": "yt", "url": val.get("url"), "title": val.get("title"), "playlist": val.get("playlist"), "n": n,
            "note": (f"Playlist: Get downloads all {n} videos into one folder. " if val.get("playlist") else "") +
                    "Downloads at the best quality YouTube has (best video + best audio, nothing re-encoded; music: the original audio stream)."}


def grab(val, cat, title):
    jid = uuid.uuid4().hex[:12]
    folder = _safe(title or val.get("title"))
    job = {"id": jid, "url": val["url"], "cat": cat if cat in E.CATS else "other", "title": title or val.get("title"),
           "folder": folder, "playlist": bool(val.get("playlist")), "audio": cat in ("music", "audiobooks"), "t": time.time()}
    tmp = os.path.join(QDIR, jid + ".tmp")
    json.dump(job, open(tmp, "w"), ensure_ascii=False); os.replace(tmp, os.path.join(QDIR, jid + ".json"))
    _status(jid, dict(job, state="Queued", progress=0.0, speed=0, eta=None, size=0))
    return {"ok": True, "via": "YouTube (yt-dlp)", "folder": folder, "id": jid}


def _status(jid, st):
    p = os.path.join(SDIR, jid + ".json")
    json.dump(st, open(p + ".tmp", "w"), ensure_ascii=False); os.replace(p + ".tmp", p)


def downloads():
    out = []
    now = time.time()
    for f in os.listdir(SDIR):
        if not f.endswith(".json"):
            continue
        try:
            st = json.load(open(os.path.join(SDIR, f)))
        except Exception:
            continue
        if st.get("state") in ("Done", "Failed", "Cancelled") and now - st.get("finished", now) > 3 * 86400:
            try: os.remove(os.path.join(SDIR, f))
            except OSError: pass
            continue
        out.append(st)
    out.sort(key=lambda x: -x.get("t", 0))
    return out


def action(b):
    a, jid = b.get("action"), re.sub(r"[^0-9a-f]", "", str(b.get("id") or ""))
    if a == "yt_cancel" and jid:
        open(os.path.join(CDIR, jid), "w").close()
        q = os.path.join(QDIR, jid + ".json")
        if os.path.exists(q):                           # not started yet: drop it right here
            os.remove(q)
            try:
                st = json.load(open(os.path.join(SDIR, jid + ".json")))
                _status(jid, dict(st, state="Cancelled", finished=time.time()))
            except Exception:
                pass
        return {"ok": True}
    if a == "yt_remove" and jid:
        try: os.remove(os.path.join(SDIR, jid + ".json"))
        except OSError: pass
        return {"ok": True}
    if a == "yt_clear":
        n = 0
        for st in downloads():
            if st.get("state") in ("Done", "Failed", "Cancelled"):
                try: os.remove(os.path.join(SDIR, st["id"] + ".json")); n += 1
                except OSError: pass
        return {"ok": True, "removed": n}
    raise ValueError("unknown YouTube action")
