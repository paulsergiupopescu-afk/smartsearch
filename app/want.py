"""Wanted: things you are looking for. Smart Search keeps searching every tracker + Soulseek and grabs a match.

  * Every item is re-checked every 6 h (staggered); "Check now" runs it at once.
  * A hit must pass the item's rules: artist/album words (or the old need_all/need_any/exclude regexes),
    the wanted format (reel / cassette / vinyl / CD / lossless / hi-res), and real content evidence in the
    title (audio or video words: a "Cassette Sleeve" scan never qualifies for a grab).
  * auto = grab the best qualifying copy once (lossless first, then seeders / free slot). Off for items imported
    from the old script (their rules were made for notifications and are loose).
  * New hits and grabs are appended to /data/wanted-events.json (watch it to send yourself notifications).
Routes (auth checked by server.py):  GET /api/x/wanted   POST /api/x/wanted {action, ...}
"""
import json, re, threading, time, uuid

S = None
E = None
EVERY = 6 * 3600
LOCK = threading.Lock()
ITEMS = []
CATS = ("music", "movies", "tv", "audiobooks", "books", "games", "software", "other")
FMTS = {"any": "Any format", "reel": "Reel-to-reel", "cassette": "Cassette", "vinyl": "Vinyl", "cd": "CD",
        "lossless": "Lossless", "hires": "Hi-Res 24-bit", "vhs": "VHS rip"}
TZ = {"music": [3000], "movies": [2000], "tv": [5000], "audiobooks": [3000, 7000], "books": [7000], "games": [1000, 4000],
      "software": [4000]}
AUDIO_EVID = re.compile(r"(?i)\b(flac|mp3|wav|ape|alac|aac|m4a|ogg|opus|dsd\d*|dsf|dff|wv|wavpack|lossless|kbps|"
                        r"(16|24|32)[ -]?bit|(16|24|32)\s?[/-]\s?(44|48|88|96|176|192)|vinyl ?rip|tape ?rip|cd ?rip|eac|web|"
                        r"tracks|image\s?\+\s?\.?cue|cue|album|discography)\b")
VIDEO_EVID = re.compile(r"(?i)\b(mkv|avi|mp4|m4v|mpg|vob|iso|1080[pi]|720p|480p|576p|dvd(rip|5|9)?|tvrip|satrip|vhs-?rip|x26[45]|"
                        r"hevc|h\.?26[45]|xvid|divx|web-?rip|web-?dl|bd-?rip|blu-?ray|hdtv|episod\w*|serie\w*|serial|capitulo\w*|s\d\d\s?e\d\d)\b")
LOSSLESS_RX = re.compile(r"(?i)\b(flac|lossless|alac|ape|wv|wavpack|wav|aiff|dsd\d*|dsf|dff|(24|32)[ -]?bit|(24|32)\s?[/-]\s?\d{2,3})\b")
HIRES_RX = re.compile(r"(?i)\b((24|32)[ -]?bit|(24|32)\s?[/-]\s?(48|88|96|176|192|352|384)|dsd\d*|dsf|dff|hi-?res|tr24)\b")


def _save():
    E._save("wanted.json", [{k: v for k, v in w.items() if k != "_busy"} for w in ITEMS])


def _event(kind, w, text):
    ev = E._load("wanted-events.json", [])
    ev.append({"id": uuid.uuid4().hex[:12], "t": int(time.time()), "kind": kind, "item": w["id"], "name": w["name"], "text": text[:3500]})
    E._save("wanted-events.json", ev[-200:])


# ---------------------------------------------------------------- matching
def fmt_ok(fmt, text):
    if not fmt or fmt == "any":
        return True
    if fmt == "reel":
        import reel
        return reel.is_reel(text)
    if fmt == "lossless":
        return bool(LOSSLESS_RX.search(text))
    if fmt == "hires":
        return bool(HIRES_RX.search(text))
    if fmt == "vhs":
        return bool(re.search(r"(?i)vhs", text))
    if fmt == "cassette":       # 2026-11-27: the shelf's strict detector ("Purple Tape Recordz" is a label, not a cassette rip)
        import cass
        return cass.is_cassette(text, strict="\\" not in text)       # torrent titles need rip evidence; Soulseek paths a bit less
    key = {"cassette": "Cassette", "vinyl": "Vinyl", "cd": "CD"}[fmt]
    rx = S.FORMATS[key]["rx"]
    return bool(re.search(rx, S.norm(text)) or re.search(rx, text.lower()) or (fmt == "cassette" and "кассет" in text.lower()))


# 2026-11-28 ("The Infamous (Demo Tape)" matched "The Infamous Mobb Deep"): another version of the music is not the album
VARIANT_RX = re.compile(r"(?i)\b(demo(s| tape)?|live|bootleg|remix(es)?|instrumentals?|karaoke|tribute|a ?cappella|acapella|"
                        r"covers?|unreleased|outtakes?|rehearsals?|sessions?|radio ?show|interview|8-?bit|lullaby|piano versions?)\b")

def rules_ok(w, text):
    t = text.lower()
    if any(re.search(p, t) for p in w.get("exclude") or []):
        return False
    if w.get("cat") == "music":                         # a variant word in the hit that the wanted title does not have -> other music
        want_words = set(m.group(0).lower() for m in VARIANT_RX.finditer(" ".join([w.get("q") or "", w.get("album") or "", w.get("name") or ""])))
        got = set(m.group(0).lower() for m in VARIANT_RX.finditer(text))
        if got - want_words:
            return False
    cn = S.alnum(w.get("catno") or "")
    if len(cn) >= 5 and cn in S.alnum(text):       # the exact catalog number from the Discogs link
        return True
    if w.get("need_all") or w.get("need_any"):
        return (all(re.search(p, t) for p in w.get("need_all") or [])
                and (not w.get("need_any") or any(re.search(p, t) for p in w["need_any"])))
    if w.get("artist"):
        if E.relevance(w["artist"], text) < 0.85:
            return False
        return E.relevance(w.get("album") or w["q"], text) >= 0.85
    return E.relevance(w["q"], text) >= 0.85


def evidence_ok(w, h):
    """Content evidence for an automatic grab: Soulseek folders show their files; torrents only their title."""
    if h["src"] == "slsk":                                  # min_files: the full album (2026-11-28, incomplete-copy rule)
        return h.get("files", 0) >= max(w.get("min_files") or 0, 1 if w["cat"] in ("movies", "tv") else 2)
    rx = VIDEO_EVID if w["cat"] in ("movies", "tv") else AUDIO_EVID if w["cat"] in ("music", "audiobooks") else None
    return bool(rx.search(h["raw"])) if rx else True


def hit_lossless(h):
    return bool(LOSSLESS_RX.search(h["raw"] + " " + " ".join(h.get("exts") or [])))


def key_of(h):
    return f"slsk|{h['user']}|{h['dir']}" if h["src"] == "slsk" else f"torrent|{h.get('hash') or h['raw']}"


# ---------------------------------------------------------------- searching
def torrent_queries(w):
    qs = list(w.get("jackett") or [])
    if not qs:
        q = w["q"]
        qs = [q] + {"reel": [f"{q} R2R", f"{q} Reel-To-Reel"], "cassette": [f"{q} cassette", f"{q} кассета"],
                    "vinyl": [f"{q} vinyl", f"{q} LP"], "vhs": [f"{q} VHS"]}.get(w.get("fmt"), [])
    return qs + [x for x in w.get("extra") or [] if x not in qs]


def slsk_queries(w):
    qs = list(w.get("slsk") or [])
    if not qs:
        qs = [w["q"]] + ([f"{w['q']} vhs"] if w.get("fmt") == "vhs" else [])
        if w.get("catno"):
            qs.append(re.sub(r"[^\w\s-]+", " ", w["catno"]).strip())
    return qs


# ---- video choice (fastest + best quality: 4K preferred for films, Full HD for TV)
VIDEO_BAD = re.compile(r"(?i)\b(cam|hd-?cam|camrip|ts|hd-?ts|telesync|tele-?cine|tc|screener|scr|dvd-?scr|bd-?scr|r5|workprint|trailer|"
                       r"sample|teaser|3d|hsbs|sbs|pre-?dvd|predvd|dvd-?scr|hq-?clean)\b")

def video_tier(raw, prefer="2160"):
    t = raw.lower()
    res = 4 if re.search(r"2160p|\b4k\b|\buhd\b", t) else 3 if re.search(r"1080[pi]", t) else 2 if "720p" in t else 1
    if prefer == "1080": res = {4: 3.2, 3: 4, 2: 2, 1: 1}[res]                       # TV: Full HD first, 4K episodes are huge
    src = 0.6 if "remux" in t else 0.4 if re.search(r"blu-?ray|bdrip|brrip", t) else 0.3 if re.search(r"web-?dl", t) else 0.2 if re.search(r"web-?rip|\bweb\b", t) else 0.1 if "hdtv" in t else 0
    hdr = 0.1 if prefer == "2160" and re.search(r"\bhdr|dolby.?vision|\bdv\b", t) else 0
    return res + src + hdr

def video_ok(w, raw):
    """the right film / episode: no cinema copies, the right year (±1) for films, the exact episode for TV"""
    if VIDEO_BAD.search(raw): return False
    # Dolby-Vision-only releases (DV without an HDR10 base layer, profile 5) don't play on many TVs -> only accept DV when HDR/HDR10 is in the title too (profile 8), else non-DV
    if re.search(r"(?i)\b(dv|dovi|dolby.?vision)\b", raw) and not re.search(r"(?i)\bhdr(10)?\+?\b", raw): return False
    if w.get("episode"):
        m = re.match(r"S(\d+)E(\d+)", w["episode"], re.I); s_, e_ = int(m.group(1)), int(m.group(2))
        return bool(re.search(rf"(?i)\bS0?{s_}\s?E0?{e_}\b|\b{s_}x0?{e_}\b", raw))
    if w["cat"] == "movies" and w.get("year"):
        ys = [int(y) for y in re.findall(r"(?<!\d)(19\d\d|20\d\d)(?!\d)", raw)]
        return any(abs(y - int(w["year"])) <= 1 for y in ys)
    return True

def video_rank(w, h):
    """speed-aware quality: the best tier that has a fast source (>= 5 seeders / free Soulseek slot) wins"""
    fast = (h.get("seeders") or 0) >= 5 if h["src"] == "torrent" else bool(h.get("slot"))
    tier = video_tier(h["raw"] + " " + (h.get("path") or ""), w.get("prefer") or ("1080" if w["cat"] == "tv" else "2160"))
    return (tier if fast else tier - 1.5), (h.get("seeders") or 0) + (4 if h.get("slot") else 0)

def search(w):
    hits, errors = {}, []
    fmt = "any" if (w.get("need_all") or w.get("need_any")) else w.get("fmt")     # custom rules already say which formats count
    for q in torrent_queries(w):
        try:
            res, _ = E.fan_out(q, TZ.get(w["cat"], E.ALL_TZ), None, deadline=35)
            if w["cat"] in ("music", "movies", "tv", "audiobooks", "books"):
                # RuTracker is where most rare rips live; ask it by name too (fan_out skips a site for 10 min after 2 failures)
                res += E.fan_out(q, TZ.get(w["cat"], E.ALL_TZ), ["rutracker"], deadline=35)[0]
        except Exception as e:
            errors.append(f"torrents “{q}”: {e}"[:140]); continue
        for r in res:
            t = r.get("Title") or ""
            if r.get("TrackerId") in E.PRIVATE_IX:
                continue
            if not rules_ok(w, t) or not fmt_ok(fmt, t):
                continue
            if w["cat"] in ("movies", "tv") and not video_ok(w, t):
                continue
            it = E.torrent_item(r)
            h = {"src": "torrent", "where": it["tracker"] or "Torrent", "raw": t, "size": it["size"], "seeders": it["seeders"],
                 "date": it["date"], "details": it["details"], "hash": it["hash"], "tags": it["tags"],
                 "_link": r.get("MagnetUri") or r.get("Link")}
            hits.setdefault(key_of(h), h)
    gcat = w["cat"] if w["cat"] in ("music", "movies", "tv", "audiobooks", "books") else "all"
    for q in slsk_queries(w):
        try:
            resp = S.run_search(re.sub(r"[^\w\s'-]+", " ", q).strip(), None, background=True)
        except Exception as e:
            errors.append(f"Soulseek “{q}”: {e}"[:140]); continue
        for g in E.slsk_groups(q, resp, gcat):
            text = g["dir"] + " " + (g["title"] if g.get("single") else "")
            if g["locked"] or not rules_ok(w, text) or not fmt_ok(fmt, text):
                continue
            if w["cat"] in ("movies", "tv") and not video_ok(w, text):
                continue
            h = {"src": "slsk", "where": "Soulseek", "raw": [p for p in g["dir"].split("\\") if p][-1] if g["dir"] else g["title"],
                 "path": g["dir"], "user": g["user"], "dir": g["dir"], "files": g["files"], "size": g["size"], "slot": bool(g["slot"]),
                 "queue": g["queue"], "tags": g["tags"], "ref": g["ref"], "mirrors": g.get("mirrors", 0),
                 "exts": sorted({f["filename"].rpartition(".")[2].lower() for f in g.get("_files") or []})}
            hits.setdefault(key_of(h), h)
        time.sleep(2)
    return list(hits.values()), errors


def qbit_watch(w):
    out = []
    for h in w.get("qbit_watch") or []:
        try:
            l = E.qbit_get("/api/v2/torrents/info", {"hashes": h})
            if l:
                t = l[0]
                out.append({"hash": h, "name": t.get("name"), "progress": t.get("progress", 0), "seeds": t.get("num_seeds", 0),
                            "state": t.get("state")})
        except Exception as e:
            out.append({"hash": h, "error": str(e)[:100]})
    return out


def check(w):
    with LOCK:
        if w.get("_busy"):
            return
        w["_busy"] = True
    w["state"] = "checking"
    try:
        _check(w)
    finally:
        w.pop("_busy", None)
        if w.get("state") == "checking":
            w["state"] = state_of(w)


def _check(w):
    try:
        hits, errors = search(w)
        qb = qbit_watch(w)
    except Exception as e:
        import traceback; traceback.print_exc()
        hits, errors, qb = w.get("hits") or [], [str(e)[:160]], w.get("qbit") or []
    for h in hits:
        h["ok"] = evidence_ok(w, h)
        h["lossless"] = hit_lossless(h)
    if w["cat"] in ("movies", "tv"):
        hits.sort(key=lambda h: (-int(h["ok"]),) + tuple(-x for x in video_rank(w, h)))
    else:
        hits.sort(key=lambda h: (-int(h["ok"]), -int(h["lossless"]), -((h.get("seeders") or 0) + (4 if h.get("slot") else 0))))
    with LOCK:
        if w not in ITEMS:              # removed while it was being checked: no events, no grab
            return
        seen = set(w.get("seen") or [])
        new = [h for h in hits if key_of(h) not in seen]
        w.update(hits=hits[:40], errors=errors[-4:], last=time.time(), next=time.time() + EVERY, qbit=qb)
        w["seen"] = sorted(seen | {key_of(h) for h in hits})[-400:]
        if new:
            w["found_at"] = time.time()
            _event("found", w, "\n".join(f"{h['where']}{' (' + str(h.get('seeders')) + ' seeds)' if h['src'] == 'torrent' else ''}: {h['raw']}"
                                         for h in new[:12]))
        for q in qb:
            k = f"qbit|{q['hash']}|seeded"
            if (q.get("seeds") or q.get("progress")) and k not in seen:
                w["seen"].append(k)
                _event("seeded", w, f"qBittorrent: {q.get('name')} found a seeder ({round((q.get('progress') or 0) * 100)}% done)")
        if w.get("auto") and not w.get("grabbed") and _mode() == "auto":    # Settings › Jobs "Ask me": matches wait on the Wanted page
            pick = next((h for h in hits if h["ok"] and fmt_ok(w.get("fmt"), h["raw"] + " " + h.get("path", "")) and (h["lossless"] or not (w.get("lossless") or w.get("fmt") in ("lossless", "hires")))
                         and ((h["src"] == "torrent" and (h.get("seeders") or 0) > 0) or (h["src"] == "slsk" and (h.get("queue") or 0) < 60))), None)
            if pick:
                try:
                    ref = pick["ref"] if pick["src"] == "slsk" else "t:" + E.link_token(pick["_link"])
                    r = E.grab({"ref": ref, "cat": w["cat"] if w["cat"] in E.CATS else "other", "title": w.get("title") or w["q"],
                                "reel": w.get("fmt") == "reel"})
                    w["grabbed"] = {"t": time.time(), "via": r.get("via"), "what": pick["raw"], "where": pick["where"]}
                    _event("grabbed", w, f"Downloading via {r.get('via')}: {pick['raw']} ({pick['where']})")
                    print(f"wanted: grabbed {pick['raw']} for {w['name']}", flush=True)
                except Exception as e:
                    w["errors"] = (w.get("errors") or []) + [f"grab failed: {e}"[:160]]
        w["state"] = state_of(w)
        _save()


def _mode():
    try:
        import ctl
        return ctl.settings()["modes"].get("wanted", "auto")
    except Exception:
        return "auto"


def state_of(w):
    if w.get("done"):
        return "done"
    if w.get("grabbed"):
        return "grabbed"
    if w.get("hits"):
        return "found"
    return "watching"


def loop():
    with LOCK:
        if not ITEMS:
            ITEMS.extend(E._load("wanted.json", []) or _import_old())
            for w in ITEMS:
                w["state"] = state_of(w)
            _save()
    time.sleep(120)
    while True:
        due = sorted((w for w in list(ITEMS) if not w.get("done") and not w.get("grabbed") and w.get("next", 0) <= time.time()),
                     key=lambda w: w.get("next", 0))
        if _mode() == "paused":    # Settings › Jobs: Wanted paused (Check now on the Wanted page still works)
            due = []
        for w in due[:1]:          # one item per minute: gentle on Soulseek (background search budget) and the trackers
            check(w)
        time.sleep(60)


def _import_old():
    """One-time import of /data/wanted-import.json (an older watch list, if present) + the reel watch list."""
    old = E._load("wanted-import.json", [])
    seen_old = set(E._load("wanted-seen-import.json", []))
    out, now = [], time.time()
    for i, x in enumerate(old):
        name = x["name"]
        low = (x["id"] + " " + name).lower()
        cat = "tv" if x.get("kind") == "video" else "music"
        fmt = "reel" if "reel" in low else "cassette" if re.search(r"caset|cassette", low) else "any"
        out.append({"id": x["id"], "name": name, "q": (x.get("jackett") or x.get("slsk") or [name])[0], "cat": cat, "fmt": fmt,
                    "slsk": x.get("slsk") or [], "jackett": x.get("jackett") or [], "need_all": x.get("need_all") or [],
                    "need_any": x.get("need_any") or [], "exclude": x.get("exclude") or [], "note": x.get("note", ""),
                    "qbit_watch": x.get("qbit_watch") or [], "lossless": "lossless" in low, "auto": False,
                    "done": bool(x.get("done")), "added": now, "next": now + 300 + i * 240, "origin": "daily script",
                    "seen": sorted(k for k in seen_old if any(k.startswith(p) for p in ("slsk|", "torrent|", "qbit|")))})
    return out


DG_FMT = [("Reel-To-Reel", "reel"), ("Cassette", "cassette"), ("Vinyl", "vinyl"), ("CD", "cd")]


def resolve_link(text):
    """A pasted Discogs (release/master) or IMDb link -> what to look for. None when it isn't one of those links.
    Discogs release: artist, album, year, format (Cassette/Vinyl/CD/Reel-To-Reel) and catalog number.
    Discogs master: artist, album, year (no single format). IMDb: title, year, movie or TV."""
    t = text or ""
    m = S.URL_DISCOGS.search(t)
    if m:
        kind, did = m.group(1).lower(), m.group(2)
        if kind == "release":
            rel = S.discogs_release(did)
        else:
            rel = S.cached(f"dm{did}", lambda: S.discogs.get(f"https://api.discogs.com/masters/{did}"))
        if not rel or not rel.get("title"):
            raise ValueError("Discogs didn't answer for that link; try again in a minute")
        artist = " & ".join(S.clean_artist(a.get("name")) for a in rel.get("artists") or [] if a.get("name")) or ""
        names = [f.get("name") for f in rel.get("formats") or []]
        fmt = next((k for dn, k in DG_FMT if dn in names), None) if kind == "release" else None
        catno = None
        if kind == "release":
            catno = next((l.get("catno") for l in rel.get("labels") or [] if S.norm(l.get("catno")) not in ("none", "", "n a")), None)
        return {"src": "discogs", "kind": kind, "id": did, "artist": artist, "album": rel["title"].strip(), "year": rel.get("year") or None,
                "fmt": fmt, "catno": catno, "cat": "music", "country": rel.get("country"), "url": m.group(0),
                "formats": ", ".join(filter(None, names + sum([f.get("descriptions") or [] for f in rel.get("formats") or []], [])))}
    m = E.IMDB_RX.search(t)
    if m and ("imdb" in t.lower() or re.fullmatch(r"\s*tt\d+\s*", t)):
        d = E.imdb_lookup(m.group(1))
        if not d or not d.get("title"):
            raise ValueError("IMDb doesn't know that link")
        tv = (d.get("type") or "").startswith("tv") and d.get("type") not in ("tvMovie", "tvSpecial")
        return {"src": "imdb", "id": m.group(1), "title": d["title"], "year": d.get("year"), "cat": "tv" if tv else "movies",
                "poster": d.get("poster"), "url": f"https://www.imdb.com/title/{m.group(1)}/"}
    return None


def add(b):
    q = re.sub(r"\s+", " ", (b.get("q") or "").strip())[:300]
    artist = (b.get("artist") or "").strip()[:300]
    album = (b.get("album") or "").strip()[:300]
    cat = b.get("cat") if b.get("cat") in CATS else "music"
    fmt = b.get("fmt") if b.get("fmt") in FMTS else "any"
    extra = [x for x in (b.get("extra") or []) if isinstance(x, str)][:4]
    found = None
    for field in (q, album, artist):
        found = resolve_link(field) if field else None
        if found:
            break
    meta = {}
    if found and found["src"] == "discogs":
        artist, album, cat = found["artist"], found["album"], "music"
        q = f"{artist} {album}".strip()
        if fmt == "any" and found["fmt"]:
            fmt = found["fmt"]                     # the link says which edition: cassette / vinyl / CD / reel
        if found.get("catno") and found["catno"] not in extra:
            extra.append(found["catno"])
        meta = {"link": found["url"], "year": found["year"], "catno": found.get("catno"), "formats": found.get("formats"),
                "country": found.get("country")}
    elif found and found["src"] == "imdb":
        artist, album, cat = "", "", found["cat"]
        q = f"{found['title']} {found['year']}" if cat == "movies" and found.get("year") else found["title"]
        meta = {"link": found["url"], "year": found["year"], "poster": found.get("poster")}
    elif re.search(r"https?://", q + album + artist):
        raise ValueError("Only Discogs and IMDb links are understood here; or just type the name")
    if not q:
        q = f"{artist} {album}".strip()
    if not q:
        raise ValueError("Type what you're looking for")
    base = (f"{artist} – {album}" if artist and album else (found or {}).get("title") or q)
    bits = [FMTS[fmt] if fmt != "any" else "", str(meta.get("year") or "") if found else "", meta.get("catno") or ""]
    name = base + (f" ({', '.join(x for x in bits if x)})" if any(bits) else "")
    with LOCK:
        for w in ITEMS:
            if S.norm(w["q"]) == S.norm(q) and w.get("fmt", "any") == fmt and not w.get("done"):
                return {"ok": True, "dup": True, "id": w["id"]}
        w = {"id": uuid.uuid4().hex[:10], "name": name, "q": q, "artist": artist, "album": album, "cat": cat, "fmt": fmt,
             "lossless": bool(b.get("lossless")), "auto": b.get("auto", True) is not False, "added": time.time(), "next": 0,
             "state": "checking", "extra": extra, "title": name, "origin": b.get("origin") or "Smart Search",
             **{k: b[k] for k in ("prefer", "episode", "year", "plex_guid", "min_files") if b.get(k)},
             **({"from": found["src"], **{k: v for k, v in meta.items() if v}} if found else {})}
        ITEMS.insert(0, w)
        _save()
    threading.Thread(target=check, args=(w,), daemon=True).start()
    return {"ok": True, "id": w["id"], "name": name, "cat": cat, "fmt": fmt, "from": (found or {}).get("src")}


def action(b):
    a = b.get("action")
    if a == "add":
        return add(b)
    with LOCK:
        w = next((x for x in ITEMS if x["id"] == b.get("id")), None)
        if not w:
            raise ValueError("not on the wanted list any more")
        if a == "remove":
            ITEMS.remove(w)
        elif a == "auto":
            w["auto"] = bool(b.get("auto"))
            if w["auto"] and w.get("hits") and not w.get("grabbed"):
                w["next"] = 0          # the loop picks it up within a minute and grabs a qualifying hit
        elif a == "check":
            w["state"] = "checking"
            threading.Thread(target=check, args=(w,), daemon=True).start()
        elif a == "reset":             # the grabbed copy was bad: keep watching (that copy stays "seen")
            w.pop("grabbed", None)
            w["next"] = 0
        elif a == "edit":
            if b.get("fmt") in FMTS:
                w["fmt"] = b["fmt"]
            if "auto" in b:
                w["auto"] = bool(b["auto"])
            if "lossless" in b:
                w["lossless"] = bool(b["lossless"])
            w["next"] = 0
        elif a == "done":
            w["done"] = not w.get("done")
        elif a == "grab":              # one hit, by hand
            h = (w.get("hits") or [])[int(b.get("hit", -1))]
            ref = h["ref"] if h["src"] == "slsk" else "t:" + E.link_token(h["_link"])
            r = E.grab({"ref": ref, "cat": w["cat"] if w["cat"] in E.CATS else "other", "title": w.get("title") or w["q"],
                        "reel": w.get("fmt") == "reel" or __import__("reel").is_reel(h["raw"])})
            w["grabbed"] = {"t": time.time(), "via": r.get("via"), "what": h["raw"], "where": h["where"], "manual": True}
            w["state"] = state_of(w)
            _save()
            return {"ok": True, **{k: r.get(k) for k in ("via", "where", "status", "queued")}}
        if w in ITEMS:
            w["state"] = state_of(w) if w.get("state") != "checking" else "checking"
        _save()
    return {"ok": True}


def view(fmt=None):
    with LOCK:
        out = []
        for w in ITEMS:
            if fmt and w.get("fmt") != fmt:
                continue
            v = {k: x for k, x in w.items() if k not in ("seen", "hits", "need_all", "need_any", "exclude", "slsk", "jackett", "_busy")}
            v["hits"] = [{k: x for k, x in h.items() if not k.startswith("_")} for h in (w.get("hits") or [])[:15]]
            v["nhits"] = len(w.get("hits") or [])
            v["rules"] = bool(w.get("need_all") or w.get("need_any"))
            out.append(v)
    order = {"checking": 0, "found": 1, "grabbed": 2, "watching": 3, "done": 4}
    out.sort(key=lambda v: (order.get(v.get("state"), 5), -(v.get("found_at") or v.get("added") or 0)))
    return {"items": out, "fmts": FMTS, "cats": list(CATS)}


def bind(server_module, engine_module):
    global S, E
    S, E = server_module, engine_module
    threading.Thread(target=loop, daemon=True).start()
