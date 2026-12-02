"""ctl.py — Smart Search control panel API (only with HOST_TOOLS=1).

The container can't run host scripts, so every button press is written as a request file that the host's
runner picks up and executes (your own script; see README "Host tools"). This module only
reads / writes files in /data/control:
  GET  /api/x/ctl/state            settings, job list, recent results, history, decision cards, Tape Lab pause state
  GET  /api/x/ctl/results?ids=a,b  progress of specific presses
  GET  /api/x/ctl/album?n=<folder> one album from the host's library index (+ its running / recent actions)
  POST /api/x/ctl {op:"run", action, args, confirm} -> {id}
       {op:"cancel", id} · {op:"mode", job, mode} · {op:"rule", key, value} · {op:"decide", card, choice, value}
"""
import json, os, re, time, uuid

E = None
CTL = None

# Jobs shown in Settings › Jobs. kind: how "Auto / Ask me / Paused" applies.
#   modes = the switches it supports; run = job.run key in control-run.py (or a special container action)
JOBS = [
    {"key": "organizer", "name": "Organizer", "sub": "Files finished downloads into Navidrome, Plex, Audiobookshelf and Books (every 5 min)",
     "modes": ["auto", "ask", "paused"], "run": "sync"},
    {"key": "tapelab", "name": "Tape Lab", "sub": "Speed, drift, azimuth and EQ for reel, cassette and vinyl imports · Auto = running, Paused = nothing new starts",
     "modes": ["auto", "ask", "paused"], "run": "tapelab"},
    {"key": "wanted", "name": "Wanted", "sub": "Checks every Wanted item every 6 h and grabs the best match · Ask me: matches wait on the Wanted page for your Grab",
     "modes": ["auto", "ask", "paused"], "run": "wanted"},
    {"key": "slsk_fallback", "name": "Soulseek retry", "sub": "Failed Soulseek files: retry, or the identical file from another user (every 10 min)",
     "modes": ["auto", "paused"], "run": "slsk_fallback"},
    {"key": "postimport", "name": "After import", "sub": "J-cards, exact covers, embedded art, completeness and DR after every music sync",
     "modes": ["auto", "paused"], "run": "postimport"},
    {"key": "sports_expire", "name": "Sports clean-up", "sub": "Deletes sports games a set number of days after the game (daily 04:30)",
     "modes": ["auto", "ask", "paused"], "run": "sports_expire"},
    {"key": "disk_guard", "name": "Disk guard", "sub": "Pauses torrents writing to a drive that is almost full (every 10 min)",
     "modes": ["auto", "paused"], "run": "disk_guard"},
    {"key": "tape_harvest", "name": "Cassette finder", "sub": "Collects cassette rips seen on Soulseek for the Cassette shelf (every 2 h)",
     "modes": ["auto", "paused"], "run": "tape_harvest"},
    {"key": "lyrics", "name": "Lyrics sync", "sub": "Aligns lyrics to the singing (Whisper), one album at a time",
     "modes": ["auto", "paused"], "run": "lyrics"},
    {"key": "plex_watchlist", "name": "Plex watchlist", "sub": "Films added to the Plex watchlist are downloaded (4K first)",
     "modes": ["auto", "paused"], "run": "plex_watchlist"},
    {"key": "tv_follow", "name": "TV follow", "sub": "New episodes of followed shows", "modes": ["auto", "paused"], "run": "tv_follow"},
]
JOB_KEYS = {j["key"] for j in JOBS}
LIB_JOBS = [   # whole-library passes (Settings › Library)
    {"run": "covers", "name": "All covers", "sub": "Cover Art Archive cover of each album's own format"},
    {"run": "dr_scan", "name": "DR of new albums", "sub": "Albums without a DR yet"},
    {"run": "complete", "name": "Incomplete albums", "sub": "Missing tracks go to Wanted (full album, same medium)"},
    {"run": "origin", "name": "Origin labels", "sub": "[Country · Format · Year · 1st · DR]"},
    {"run": "artwork_sync", "name": "Art → Nextcloud", "sub": "Album Art folder in Nextcloud"},
]
RULES = {   # key: (type, default, label, help)
    "sports_days": ("int", 30, "Delete sports after", "days after the game"),
    "analog_to_tapelab": ("bool", True, "Analog → Tape Lab", "Reel, cassette and vinyl, right after they reach Navidrome"),
    "postimport_on_sync": ("bool", True, "DR + cover on sync", ""),
    "subs_on_sync": ("bool", False, "Subtitles on sync", "Up to 20 movies and episodes per sync"),
}
LOCKED = [("Never remove tape hiss", "Tape Lab fixes speed, azimuth and EQ only"),
          ("Tape Lab keeps the best version per track", "Closest to the official release when it isn't sure"),
          ("Several pressings of an album are kept", "A new pressing never replaces another one")]


def bind(engine_module):
    global E, CTL
    E = engine_module
    CTL = os.path.join(E.DATA, "control")
    for d in ("requests", "results"):
        os.makedirs(os.path.join(CTL, d), exist_ok=True)


def rj(name, d):
    try:
        with open(os.path.join(CTL, name)) as f:
            return json.load(f)
    except Exception:
        return d


def wj(name, v):
    p = os.path.join(CTL, name)
    tmp = f"{p}.{uuid.uuid4().hex[:6]}.tmp"
    with open(tmp, "w") as f:
        json.dump(v, f, ensure_ascii=False, indent=1)
    os.replace(tmp, p)


def settings():
    s = rj("settings.json", {}) or {}
    s.setdefault("modes", {}); s.setdefault("rules", {})
    return s


def results(ids=None, limit=40):
    out = []
    d = os.path.join(CTL, "results")
    try:
        names = [f for f in os.listdir(d) if f.endswith(".json")]
    except OSError:
        names = []
    if ids:
        names = [f"{i}.json" for i in ids if f"{i}.json" in names]
    else:
        names.sort(key=lambda f: os.path.getmtime(os.path.join(d, f)), reverse=True)
        names = names[:limit]
    for f in names:
        try:
            with open(os.path.join(d, f)) as fh:
                r = json.load(fh)
            r["lines"] = (r.get("lines") or [])[-12:]
            out.append(r)
        except Exception:
            pass
    return out


def tl_state():
    o = E._load("tapelab-order.json", {}) or {}
    return {"paused_all": bool(o.get("paused_all")), "since": o.get("paused_all_t")}


def brief():
    """small block for /api/x/procstatus (Progress page): Tape Lab switch, running presses, open decisions"""
    rs = [r for r in results(limit=15) if r.get("state") in ("queued", "waiting", "running") or time.time() - (r.get("finished") or 0) < 300]
    return {"tapelab": tl_state(), "results": rs, "cards": rj("cards.json", []), "modes": settings()["modes"]}


def state():
    s = settings()
    rules = {k: s["rules"].get(k, v[1]) for k, v in RULES.items()}
    return {"modes": {j["key"]: s["modes"].get(j["key"], "auto") for j in JOBS}, "jobs": JOBS, "libjobs": LIB_JOBS,
            "rules": rules, "rule_meta": {k: {"type": v[0], "label": v[2], "help": v[3]} for k, v in RULES.items()}, "locked": LOCKED,
            "results": results(limit=30), "history": list(reversed(rj("history.json", [])))[:80], "cards": rj("cards.json", []),
            "tapelab": tl_state(), "trash": (rj("library.json", {}) or {}).get("trash", [])[:40], "now": time.time()}


def album(name):
    name = os.path.basename(str(name or "")).strip()
    lib = rj("library.json", {}) or {}
    a = (lib.get("albums") or {}).get(name)
    if a is None:
        p = os.path.join(os.environ.get("LIBRARY_DIR", "/media"), "music", name)
        if not os.path.isdir(p):
            return 404, {"error": "This album is not in the library any more (renamed or deleted)."}
        a = {"tracks": None}
    acts = [r for r in results(limit=40) if os.path.basename(str((r.get("args") or {}).get("album") or "")) == name]
    a = dict(a)
    a["manual_cover"] = os.path.exists(os.path.join(os.environ.get("LIBRARY_DIR", "/media"), "music", name, ".cover-manual"))      # set by hand in Media Hub
    return 200, {"name": name, "info": a, "indexed": lib.get("t"), "actions": acts[:6]}


# ---- 2026-12-01 Media Hub lyrics picker (read-only here: the host action lyrics.apply writes the files)
AUDIO_EXT = (".flac", ".mp3", ".m4a", ".ogg", ".opus", ".wav", ".dsf")
LTS = re.compile(r"^\s*\[(\d+):(\d+(?:\.\d+)?)\]")


def flac_tags(path):
    """tiny FLAC reader (no mutagen in the container): Vorbis comments + duration"""
    out, dur = {}, 0.0
    try:
        with open(path, "rb") as f:
            if f.read(4) != b"fLaC": return out, dur
            last = False
            while not last:
                h = f.read(4)
                if len(h) < 4: break
                last, typ, ln = bool(h[0] & 0x80), h[0] & 0x7F, int.from_bytes(h[1:4], "big")
                blk = f.read(ln)
                if typ == 0 and len(blk) >= 18:
                    sr = (blk[10] << 12) | (blk[11] << 4) | (blk[12] >> 4)
                    tot = ((blk[13] & 0x0F) << 32) | int.from_bytes(blk[14:18], "big")
                    dur = tot / sr if sr else 0.0
                elif typ == 4:
                    vl = int.from_bytes(blk[0:4], "little"); i = 4 + vl
                    n = int.from_bytes(blk[i:i + 4], "little"); i += 4
                    for _ in range(n):
                        cl = int.from_bytes(blk[i:i + 4], "little"); i += 4
                        k, _, v = blk[i:i + cl].decode("utf-8", "replace").partition("="); i += cl
                        out.setdefault(k.lower(), v)
    except OSError:
        pass
    return out, dur


def _lyr_files(d, f):
    base = os.path.join(d, os.path.splitext(f)[0])
    for ext, kind in ((".lrc", "synced"), (".txt", "plain")):
        if os.path.exists(base + ext):
            try: txt = open(base + ext, encoding="utf-8", errors="replace").read()
            except OSError: txt = ""
            if ext == ".lrc" and not any(LTS.match(l) for l in txt.splitlines()): kind = "plain"
            return kind, txt
    return None, ""


def _album_path(name):
    name = os.path.basename(str(name or "")).strip()
    d = os.path.join(os.environ.get("LIBRARY_DIR", "/media"), "music", name)
    if not name or not os.path.isdir(d): raise ValueError("album not found")
    return name, d


def lyrics_album(name):
    name, d = _album_path(name)
    tr = []
    for f in sorted(x for x in os.listdir(d) if x.lower().endswith(AUDIO_EXT)):
        kind, txt = _lyr_files(d, f)
        first = next((LTS.sub("", l).strip() for l in txt.splitlines() if LTS.sub("", l).strip() and not re.match(r"^\[(ar|ti|al|by|length|offset|re|ve):", l)), "")
        tr.append({"file": f, "kind": kind, "first": first[:80]})
    lv = E._load("lyrics-view.json", {}) or {}
    q = [x for x in (lv.get("todo") or [])]
    run = [x.get("album") for x in (lv.get("running") or [])]
    return 200, {"name": name, "tracks": tr, "queued": name in q, "position": (q.index(name) + 1) if name in q else None, "running": name in run}


def lyrics_track(name, f, q=None):
    import urllib.request, urllib.parse
    name, d = _album_path(name)
    f = os.path.basename(str(f or ""))
    p = os.path.join(d, f)
    if not os.path.isfile(p): raise ValueError("track not found")
    tg, dur = flac_tags(p) if f.lower().endswith(".flac") else ({}, 0.0)
    artist = tg.get("artist") or tg.get("albumartist") or ""
    title = tg.get("title") or re.sub(r"^\d+[\s.\-_]+", "", os.path.splitext(f)[0])
    album = re.sub(r"\s*\[[^\]]*\]\s*$", "", tg.get("album") or "")
    kind, txt = _lyr_files(d, f)
    UA = {"User-Agent": "SmartSearch/1.0 (lyrics picker)"}
    qs = {"q": q} if q else {"track_name": re.sub(r"\s*[(\[].*?[)\]]", "", title).strip(), "artist_name": artist}
    cands, err = [], None
    try:
        res = json.load(urllib.request.urlopen(urllib.request.Request("https://lrclib.net/api/search?" + urllib.parse.urlencode(qs), headers=UA), timeout=20))
        for r in res[:40]:
            body = r.get("syncedLyrics") or r.get("plainLyrics") or ""
            lines = [LTS.sub("", l).strip() for l in body.splitlines() if LTS.sub("", l).strip()]
            cands.append({"id": r.get("id"), "track": r.get("trackName"), "artist": r.get("artistName"), "album": r.get("albumName"),
                          "duration": r.get("duration"), "synced": bool(r.get("syncedLyrics")), "instrumental": bool(r.get("instrumental")),
                          "lines": len(lines), "preview": lines[:4], "text": "\n".join(lines)[:6000],
                          "ddur": round(abs((r.get("duration") or 0) - dur)) if dur and r.get("duration") else None})
    except Exception as e:
        err = f"LRCLIB: {e}"
    # best first: same duration, synced, more lines; duplicates (same text) collapsed
    seen, out = set(), []
    for c in sorted(cands, key=lambda c: (c["instrumental"], c["ddur"] if c["ddur"] is not None else 99, not c["synced"], -c["lines"])):
        k = re.sub(r"\W+", "", c["text"].lower())[:400]
        if k in seen and k: continue
        seen.add(k); out.append(c)
    cur = [LTS.sub("", l).rstrip() for l in txt.splitlines() if not re.match(r"^\[(ar|ti|al|by|length|offset|re|ve):", l)]
    return 200, {"name": name, "file": f, "artist": artist, "title": title, "album": album, "duration": round(dur),
                 "current": {"kind": kind, "text": "\n".join(cur).strip()[:8000]}, "candidates": out[:25], "error": err, "query": q or f"{artist} {title}".strip()}


def lyrics_order(body):
    """2026-12-01 Media Hub queue sheet › Lyrics: move / remove albums in the lyrics queue. Writes /data/lyrics-order.json;
    the host's lyrics-order.path applies it to lyrics-todo.txt at once (lyrics-front.py)."""
    lv = E._load("lyrics-view.json", {}) or {}
    cfg = E._load("lyrics-order.json", {}) or {}
    todo = [n for n in (lv.get("todo") or []) if n not in (cfg.get("removed") or {})]
    order = [n for n in (cfg.get("order") or []) if n in todo] + [n for n in todo if n not in (cfg.get("order") or [])]
    act, name = body.get("action"), str(body.get("name") or "")[:300]
    if act in ("top", "up", "down", "bottom") and name in order:
        i = order.index(name); order.pop(i)
        j = {"top": 0, "up": max(0, i - 1), "down": min(len(order), i + 1), "bottom": len(order)}[act]
        order.insert(j, name)
    elif act == "order":
        want = [str(n)[:300] for n in (body.get("order") or []) if str(n) in order]
        order = want + [n for n in order if n not in want]
    elif act == "remove" and name:
        cfg.setdefault("removed", {})[name] = int(time.time()); order = [n for n in order if n != name]
    elif act != "get":
        return 400, {"error": "unknown lyrics queue action"}
    if act != "get":
        cfg["order"] = order; cfg["t"] = int(time.time()); E._save("lyrics-order.json", cfg)
    run = [x.get("album") for x in (lv.get("running") or [])]
    return 200, {"todo": order, "running": lv.get("running") or [], "updated": lv.get("updated")}


def upload_text(body):
    """pasted lyrics -> /data/control/uploads/<id>.txt for lyrics.apply"""
    t = str(body.get("text") or "")
    if not t.strip() or len(t) > 60000: raise ValueError("lyrics text empty or too long")
    d = os.path.join(CTL, "uploads"); os.makedirs(d, exist_ok=True)
    name = f"{uuid.uuid4().hex[:16]}.txt"
    with open(os.path.join(d, name), "w", encoding="utf-8") as f: f.write(t)
    return 200, {"upload": name}


def upload(body):
    """Media Hub "Set cover" (2026-11-30): a picture from the phone, base64 -> /data/control/uploads/<id>.<ext>; the host's
    album.cover action reads it from there (and deletes it once used)"""
    import base64
    raw = base64.b64decode(str(body.get("data") or "").split(",")[-1], validate=False)
    if len(raw) < 1000 or len(raw) > 14_000_000:
        raise ValueError("picture too small or too large")
    ext = "jpg" if raw[:3] == b"\xff\xd8\xff" else "png" if raw[:8] == b"\x89PNG\r\n\x1a\n" else "webp" if raw[8:12] == b"WEBP" else None
    if not ext:
        raise ValueError("only JPEG, PNG or WebP pictures")
    d = os.path.join(CTL, "uploads"); os.makedirs(d, exist_ok=True)
    for f in os.listdir(d):                          # leftovers older than a day
        try:
            if time.time() - os.path.getmtime(os.path.join(d, f)) > 86400: os.remove(os.path.join(d, f))
        except OSError: pass
    name = f"{uuid.uuid4().hex[:16]}.{ext}"
    with open(os.path.join(d, name), "wb") as f:
        f.write(raw)
    return 200, {"upload": name}


def request(action, args, confirm=False):
    if not re.fullmatch(r"[a-z_]+\.[a-z_]+", action or ""):
        raise ValueError("bad action")
    args = {k: v for k, v in (args or {}).items() if isinstance(k, str) and isinstance(v, (str, int, float, bool)) and len(str(v)) <= 400}
    i = time.strftime("%m%d%H%M%S") + uuid.uuid4().hex[:6]
    req = {"id": i, "action": action, "args": args, "confirm": bool(confirm), "t": time.time()}
    p = os.path.join(CTL, "requests", f"{i}.json")
    with open(p + ".part", "w") as f:
        json.dump(req, f, ensure_ascii=False)
    os.replace(p + ".part", p)
    with open(os.path.join(CTL, "results", f"{i}.json"), "w") as f:     # shows at once as "queued"
        json.dump({"id": i, "action": action, "args": args, "title": action, "state": "queued", "lines": [], "started": time.time()}, f)
    return i


def post(body):
    op = body.get("op")
    if op == "run":
        act = str(body.get("action") or "")
        if act == "organizer.run":        # existing Sync request (media-organizer-sync.path)
            return 200, E.handle(None, "POST", "/api/x/sync", {}, {"subs": settings()["rules"].get("subs_on_sync", False)})[1]
        return 200, {"id": request(act, body.get("args") or {}, body.get("confirm"))}
    if op == "lyrics_order":
        return lyrics_order(body)
    if op == "lyrics_text":
        try: return upload_text(body)
        except ValueError as e: return 400, {"error": str(e)}
    if op == "cancel":
        return 200, {"id": request("cancel.job", {"id": str(body.get("id") or "")[:40]})}
    if op == "mode":
        job, m = body.get("job"), body.get("mode")
        j = next((x for x in JOBS if x["key"] == job), None)
        if not j or m not in j["modes"]:
            return 400, {"error": "unknown job or mode"}
        s = settings(); s["modes"][job] = m; wj("settings.json", s)
        request("mode.apply", {"job": job, "mode": m})     # host: enable / disable the job's own timers (control-run.py)
        return 200, {"ok": True, "modes": s["modes"]}
    if op == "rule":
        k, v = body.get("key"), body.get("value")
        if k not in RULES:
            return 400, {"error": "unknown rule"}
        t = RULES[k][0]
        if t == "bool": v = bool(v)
        elif t == "int": v = max(1, min(int(v), 3650))
        elif t.startswith("choice:"):
            if v not in t[7:].split(","): return 400, {"error": "bad value"}
        s = settings(); s["rules"][k] = v; wj("settings.json", s)
        return 200, {"ok": True}
    if op == "decide":
        cid, choice = str(body.get("card") or "")[:400], str(body.get("choice") or "")[:40]
        cards = rj("cards.json", [])
        c = next((x for x in cards if x.get("id") == cid), None)
        if not c or choice not in c.get("options", []):
            return 400, {"error": "this decision is no longer open"}
        d = rj("decisions.json", {}); d[cid] = {"choice": choice, "value": str(body.get("value") or "")[:200], "t": time.time()}
        wj("decisions.json", d)
        wj("cards.json", [x for x in cards if x.get("id") != cid])          # answered: off the list at once
        if c.get("job") == "organizer" and choice == "approve":
            E._save("sync-request", {"subs": False, "max": 20, "t": time.time()})    # file it now, not in 5 min
        else:
            request("card.apply", {"card": cid, "title": c.get("title", "")})
        return 200, {"ok": True}
    return 400, {"error": "unknown op"}


def handle_get(p, qs):
    if p == "state":
        return 200, state()
    if p == "results":
        ids = [re.sub(r"[^A-Za-z0-9_-]", "", x)[:40] for x in (qs.get("ids") or "").split(",") if x]
        return 200, {"results": results(ids=ids)}
    if p == "album":
        return album(qs.get("n"))
    if p == "lyrics":
        try: return lyrics_album(qs.get("n"))
        except ValueError as e: return 404, {"error": str(e)}
    if p == "lyrics_track":
        try: return lyrics_track(qs.get("n"), qs.get("f"), (qs.get("q") or "").strip()[:200] or None)
        except ValueError as e: return 404, {"error": str(e)}
    if p == "library":          # Deck › Library: every album with its facts and problems (host index, control-index.py)
        lib = rj("library.json", {}) or {}
        return 200, {"t": lib.get("t"), "albums": [dict(v, name=k) for k, v in (lib.get("albums") or {}).items()]}
    return 404, {"error": "not found"}
