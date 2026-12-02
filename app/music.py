"""Music hub: browse the music world by format, genre, style, decade, country and artist.

Catalog = Discogs database search (works without a token; a DISCOGS_TOKEN adds covers + speed).
Torrents = Jackett music categories with keyword + post-filters. Library = /media/music folders.
Routes (under /api/x/music/, auth checked by server.py):
  GET facets                      formats, genres+styles, decades, countries
  GET catalog?fmt&genre&style&decade&year&country&sort&page
  GET torrents?fmt&genre&style&decade&country
  GET album?kind=master|release&id=
  GET artist?id=|name=  [&page=]
  GET artists?q=
  GET library?decade=&fmt=&q=
"""
import collections, json, os, re, threading, time, urllib.error, urllib.parse, uuid

S = None   # server module
E = None   # engine module

FORMATS = [  # key, label, discogs format, torrent query word, title regex for post-filtering, Jackett sub-category
    ("vinyl", "Vinyl", "Vinyl", "vinyl", r"\b(vinyl|lp|needle ?drop|vinyl ?rip|\[lp\])\b", None),
    ("cassette", "Cassette", "Cassette", "cassette", r"\b(cassette|tape|\[mc\]|k7)\b", None),
    ("cd", "CD", "CD", "cd", r"\b(cd|cdda|eac|xld|cd ?rip)\b", None),
    ("reel", "Reel-to-reel", "Reel-To-Reel", "reel", r"\b(reel|r2r|7[.,]?5 ?ips|15 ?ips)\b", None),
    ("sacd", "SACD / DSD", "SACD", "sacd", r"\b(sacd|dsd|dsf|dff|iso)\b", None),
    ("hires", "Hi-Res 24-bit", None, "24bit", r"\b(24[ -]?bit|24[/-](44|48|88|96|176|192)|hi-?res|tr24)\b", 3040),
    ("lossless", "Lossless FLAC", None, "flac", r"\b(flac|lossless|alac|ape|wavpack)\b", 3040),
    ("mp3", "MP3", None, "mp3", r"\b(mp3|320|v0)\b", 3010),
]
FMT = {f[0]: f for f in FORMATS}

GENRES = {   # Discogs genre -> (torrent keyword, curated Discogs styles)
    "Rock": ("rock", ["Classic Rock", "Hard Rock", "Psychedelic Rock", "Prog Rock", "Punk", "Post-Punk", "New Wave", "Alternative Rock",
                      "Indie Rock", "Grunge", "Heavy Metal", "Shoegaze", "Krautrock", "Garage Rock", "Blues Rock", "Folk Rock", "Art Rock", "Post Rock"]),
    "Electronic": ("electronic", ["House", "Techno", "Ambient", "Synth-pop", "Trance", "Drum n Bass", "Downtempo", "IDM", "Electro",
                                  "Experimental", "Disco", "Industrial", "Breakbeat", "Dubstep", "Minimal", "Trip Hop", "Italo-Disco", "Berlin-School"]),
    "Jazz": ("jazz", ["Hard Bop", "Bop", "Cool Jazz", "Modal", "Free Jazz", "Fusion", "Soul-Jazz", "Bossa Nova", "Swing", "Big Band",
                      "Contemporary Jazz", "Jazz-Funk", "Latin Jazz", "Post Bop", "Spiritual Jazz", "Vocal"]),
    "Hip Hop": ("hip hop", ["Boom Bap", "Conscious", "Gangsta", "Trap", "Instrumental", "Jazzy Hip-Hop", "Pop Rap", "Hardcore Hip-Hop",
                            "G-Funk", "Turntablism", "Abstract", "Cloud Rap"]),
    "Pop": ("pop", ["Synth-pop", "Ballad", "Europop", "Vocal", "Indie Pop", "Soft Rock", "Chanson", "J-pop", "K-pop", "Italo-Disco",
                    "Schlager", "Dance-pop", "Bubblegum"]),
    "Funk / Soul": ("soul", ["Soul", "Funk", "Disco", "Rhythm & Blues", "Neo Soul", "Gospel", "Contemporary R&B", "Northern Soul",
                             "P.Funk", "Boogie", "Afrobeat"]),
    "Classical": ("classical", ["Baroque", "Classical", "Romantic", "Modern", "Contemporary", "Opera", "Choral", "Neo-Classical",
                                "Renaissance", "Impressionist", "Minimalism"]),
    "Blues": ("blues", ["Delta Blues", "Chicago Blues", "Electric Blues", "Rhythm & Blues", "Country Blues", "Harmonica Blues",
                        "Piano Blues", "Texas Blues"]),
    "Reggae": ("reggae", ["Roots Reggae", "Dub", "Ska", "Rocksteady", "Dancehall", "Lovers Rock", "Reggae-Pop"]),
    "Latin": ("latin", ["Bossa Nova", "Samba", "Salsa", "Cumbia", "MPB", "Tango", "Bolero", "Latin Jazz", "Reggaeton", "Son"]),
    "Folk, World, & Country": ("folk", ["Folk", "Country", "Bluegrass", "Celtic", "African", "Flamenco", "Fado", "Highlife",
                                        "Afrobeat", "Balkan", "Romani", "Chanson"]),
    "Stage & Screen": ("soundtrack", ["Soundtrack", "Score", "Musical", "Theme", "Video Game Music"]),
    # not a Discogs genre: Discogs files it as style "Holiday"; the chips below narrow it by real Discogs genre (2026-11-30)
    "Christmas": ("christmas", ["Jazz", "Pop", "Rock", "Soul", "Classical", "Choral", "Country", "Blues", "Kids"]),
}
XMAS_SUB = {"Jazz": ("Jazz", None), "Pop": ("Pop", None), "Rock": ("Rock", None), "Soul": ("Funk / Soul", None),
            "Classical": ("Classical", None), "Choral": ("Classical", "Choral"), "Country": ("Folk, World, & Country", None),
            "Blues": ("Blues", None), "Kids": ("Children's", None)}


def kw(qs):
    """Torrent/Soulseek keyword for the genre/style filters."""
    if qs.get("genre") == "Christmas":
        return " ".join(["christmas"] + ([qs["style"].lower()] if qs.get("style") in XMAS_SUB else []))
    if qs.get("style"):
        return qs["style"].lower().replace("-", " ")
    if qs.get("genre") in GENRES:
        return GENRES[qs["genre"]][0]
    return ""
DECADES = [1940, 1950, 1960, 1970, 1980, 1990, 2000, 2010, 2020]
COUNTRIES = ["US", "UK", "Germany", "Japan", "France", "Italy", "Romania", "Jamaica", "Brazil", "Canada", "Netherlands",
             "Sweden", "USSR", "Europe", "Spain", "Australia"]
SORTS = {"popular": ("have", "desc"), "wanted": ("want", "desc"), "newest": ("year", "desc"), "oldest": ("year", "asc"),
         "az": ("title", "asc")}


def facets():
    return {"formats": [{"key": f[0], "label": f[1], "catalog": bool(f[2])} for f in FORMATS],
            "genres": [{"name": g, "styles": v[1]} for g, v in GENRES.items()],
            "decades": DECADES, "countries": COUNTRIES, "sorts": list(SORTS), "token": bool(S.DISCOGS_TOKEN)}


def split_title(t):
    a, sep, b = (t or "").partition(" - ")
    return (clean_name(a), b) if sep else ("", t)


def clean_name(n):
    return re.sub(r"\s*\(\d+\)$", "", re.sub(r"\*$", "", (n or "").strip())).strip()


def year_range(qs):
    if qs.get("year"):
        return qs["year"]
    if qs.get("decade"):
        d = int(qs["decade"])
        return f"{d}-{d + 9}"
    return None


def lib_badge(artist, title, year):
    hit = E.in_library(f"{artist} {title}", int(year) if str(year or "").isdigit() else None, "music")
    return hit and {"name": hit["name"], "path": hit["path"]}


# ---------------------------------------------------------------- catalog (Discogs)
def catalog(qs):
    params = {"type": "master", "per_page": 48, "page": max(1, min(int(qs.get("page") or 1), 200))}
    sort = SORTS.get(qs.get("sort") or "popular", SORTS["popular"])
    params["sort"], params["sort_order"] = sort
    if qs.get("genre") == "Christmas":
        params["style"] = "Holiday"
        g2, st2 = XMAS_SUB.get(qs.get("style") or "", (None, None))
        if g2:
            params["genre"] = g2
        if st2:
            params["style"] = st2
            params["q"] = "christmas"
    else:
        if qs.get("genre") in GENRES:
            params["genre"] = qs["genre"]
        if qs.get("style"):
            params["style"] = qs["style"][:60]
    yr = year_range(qs)
    if yr:
        params["year"] = yr
    if qs.get("country"):
        params["country"] = qs["country"][:40]
    f = FMT.get(qs.get("fmt") or "")
    if f and f[2]:
        params["format"] = f[2]
    if qs.get("q"):
        params["q"] = (params.get("q", "") + " " + qs["q"][:100]).strip()
    d = S.dq(params) or {}
    items = []
    for r in d.get("results", []):
        artist, title = split_title(r.get("title"))
        items.append({
            "kind": "master", "id": r.get("master_id") or r.get("id"), "artist": artist, "title": title, "year": r.get("year"),
            "country": r.get("country"), "genres": r.get("genre", []), "styles": r.get("style", []),
            "formats": [x for x in r.get("format", []) if x in ("Vinyl", "Cassette", "CD", "LP", "Album", "EP", "Single", "Compilation", "Reel-To-Reel", "SACD")][:4],
            "cover": r.get("cover_image") if "spacer.gif" not in (r.get("cover_image") or "") else "",
            "thumb": r.get("thumb") or "", "have": (r.get("community") or {}).get("have"),
            "lib": lib_badge(artist, title, r.get("year")),
        })
    p = d.get("pagination", {})
    return {"items": items, "page": p.get("page", 1), "pages": min(p.get("pages", 1), 200), "total": p.get("items", 0),
            "error": None if d else "Discogs didn't answer (rate limit?) — try again in a minute"}


# ---------------------------------------------------------------- torrents (Jackett)
def torrents(qs):
    words = [kw(qs)] if kw(qs) else []
    f = FMT.get(qs.get("fmt") or "")
    if f:
        words.append(f[3])
    if qs.get("q"):
        words.insert(0, qs["q"][:100])
    tz = [f[5]] if f and f[5] else [3000]
    query = " ".join(words)
    d = E.jackett_cached(query, tz, None, ttl=900)
    items = E.dedupe_torrents([E.torrent_item(r, query or None) for r in d.get("Results", [])])
    items = [i for i in items if i["cat"] in ("music", "other")]
    notes = []
    if f:
        rx = re.compile(f[4], re.I)
        keep = [i for i in items if rx.search(re.sub(r"[._]+", " ", i["title"]))]
        if keep or not items:
            items = keep
    yr = year_range(qs)
    if yr:
        a, _, b = yr.partition("-")
        lo, hi = int(a), int(b or a)
        inrange = [i for i in items if i.get("year") and lo <= i["year"] <= hi]
        if not inrange and items:
            notes.append(f"No titles mention a year in {yr}; showing all.")
        else:
            items = inrange
    for it in items:
        it["score"] = E.score(it, query, {}) if query else it["seeders"]
    for it in items[:300]:
        hit = E.in_library(it["clean"], it.get("year"), "music")
        it["lib"] = hit and {"name": hit["name"], "path": hit["path"], "kind": hit["kind"]}
    skipped = [next((x["name"] for x in E._indexers["list"] if x["id"] == i), i) for i, v in d.get("status", {}).items() if "error" in v]
    return {"results": items[:300], "query": query, "notes": notes, "skipped": skipped}


# ---------------------------------------------------------------- Soulseek (same filters, live search)
def slsk(qs):
    """Start a Soulseek search for the hub's filters; the page polls /api/x/job/<id> like a normal search."""
    words = []
    if qs.get("q"):
        words.append(qs["q"][:100])
    if kw(qs):
        words.append(kw(qs))
    f = FMT.get(qs.get("fmt") or "")
    if f:
        words.append(f[3] if f[0] != "hires" else "24bit")
    if qs.get("year"):
        words.append(str(qs["year"]))
    query = " ".join(words).strip()
    if not query:
        return {"id": None, "error": "Pick a genre, style or format first: Soulseek can't list “everything from the 1980s”."}
    rx = re.compile(f[4], re.I) if f else None
    yr = year_range(qs)

    def filt(items):
        note = None
        if rx:
            keep = [i for i in items if rx.search(i.get("path", "") + " " + i["title"]) or any(rx.search(t["t"]) for t in i["tags"])]
            items = keep
        if yr and not qs.get("year"):
            a, _, b = yr.partition("-")
            lo, hi = int(a), int(b or a)
            def years(i):
                return [int(y) for y in E.YEAR_RX.findall(i.get("path", "") + " " + i["title"])]
            inr = [i for i in items if any(lo <= y <= hi for y in years(i))]
            if inr or not items:
                items = inr
            else:
                note = f"No folder names mention a year in {yr}; showing all."
        for i in items:      # browsing albums: whole folders beat stray single tracks (score is recomputed each publish)
            i["score"] += 12 if i["files"] >= 4 else -8 if i["files"] == 1 else 0
        return items, note
    jid = E.new_job(query, "music", "slsk", filt=filt)
    return {"id": jid, "query": query}


# ---------------------------------------------------------------- Soulseek availability per album
AV = {}                       # key -> entry
AVQ = collections.deque()
AVLOCK = threading.Lock()
AVCOND = threading.Condition(AVLOCK)
AV_WORKERS = 2                # gentle on the Soulseek network: two album checks at a time
AV_MAXQ = 100                 # the page only asks for tiles on screen; older asks are dropped
AV_STALE = 60                 # a queued album nobody polled for 60 s is not checked


def av_key(artist, title):
    return S.norm(artist) + "|" + S.norm(title)


def quick_search(text):
    """A short background Soulseek search (≈10 s) for availability checks: same speed limit, dedupe and
    cache as every other search, but people's own searches always go first (server.run_search)."""
    return S.run_search(text, None, background=True, quick=True)


STRIP_T = re.compile(r"\s*[\(\[][^\)\]]*(remaster|edition|deluxe|version|mono|stereo|anniversary|expanded|bonus|soundtrack)[^\)\]]*[\)\]]", re.I)


def av_run(key, artist, title):
    t = STRIP_T.sub("", title).strip()
    various = not artist or artist.lower().startswith("various")
    q = re.sub(r"\s+", " ", re.sub(r"[^\w\s'-]+", " ", t if various else f"{artist} {t}")).strip()
    try:
        resp = quick_search(q)
        if not resp and not various:        # the server drops some phrases silently: retry with a wildcard
            fb = S.wildcard_term(q, {"artist": artist})
            if fb and fb != q:
                resp = quick_search(fb)
        groups = [g for g in E.slsk_groups(q, resp, "music") if g["rel"] >= 0.8 and g["files"] >= 2 and not g["locked"]]
    except Exception as e:
        with AVLOCK:
            AV[key] = {"state": "error", "error": str(e)[:120], "t": time.time()}
        return
    try:
        _av_finish(key, q, t, groups)
    except Exception as e:
        print("availability scoring failed", key, e, flush=True)
        with AVLOCK:
            AV[key] = {"state": "error", "error": "scoring failed", "t": time.time()}


def _av_finish(key, q, t, groups):
    tw = set(S.norm(t).split()) - S.STOP

    def own_name(g):    # album words in the folder's own name, not just a parent folder
        last = S.norm(" ".join([p for p in g["dir"].split("\\") if p][-1:]))
        return tw and tw <= set(last.split())
    for g in groups:
        g["score"] = E.score(g, q, {}) + (10 if g["files"] >= 4 else 0) + (15 if own_name(g) else -10)
        g.pop("_files", None)
        g["fmts"] = [f[0] for f in FORMATS if f[2] and re.search(f[4], g["path"] + " " + g["title"], re.I)]
    groups.sort(key=lambda g: -g["score"])
    entry = {"state": "done", "t": time.time(), "q": q, "n": len(groups) + sum(g.get("mirrors", 0) for g in groups),
             "free": sum(1 for g in groups if g["slot"]),
             "lossless": any(any(t["t"] in ("FLAC", "Hi-Res") or t["t"].lower() in S.LOSSLESS for t in g["tags"]) for g in groups),
             "hires": any(any(t["t"] == "Hi-Res" or re.fullmatch(r"24/\d+", t["t"]) for t in g["tags"]) for g in groups),
             "fmts": sorted({f for g in groups for f in g["fmts"]}), "items": groups[:40]}
    with AVLOCK:
        AV[key] = entry
        if len(AV) > 3000:          # never evict queued/running entries (a worker still owns them)
            old = [k for k in AV if AV[k].get("state") in ("done", "error")]
            for k in sorted(old, key=lambda k: AV[k].get("t", 0))[:500]:
                AV.pop(k, None)


def av_worker():
    while True:
        try:
            with AVCOND:
                while not AVQ:
                    AVCOND.wait()
                key, artist, title = AVQ.popleft()
                e = AV.get(key)
                if not e or e.get("state") != "queued":
                    continue
                if time.time() - e.get("seen", e["t"]) > AV_STALE:     # nobody is looking at this tile any more
                    AV.pop(key, None)
                    continue
                e.update(state="running", started=time.time())
            av_run(key, artist, title)
        except Exception as ex:
            print("availability worker:", ex, flush=True)
            time.sleep(1)


def start_workers():
    for _ in range(AV_WORKERS):
        threading.Thread(target=av_worker, daemon=True).start()


def av_public(e, detail):
    if not e:
        return None
    out = {k: v for k, v in e.items() if k != "items"}
    if detail:
        out["items"] = e.get("items", [])
    return out


def avail(body):
    """Body: {items:[{artist,title}], prio, detail}. Returns the state of each; unknown albums get queued."""
    out = {}
    with AVCOND:
        for it in (body.get("items") or [])[:60]:
            a, t = (it.get("artist") or "")[:120], (it.get("title") or "")[:160]
            if not t:
                continue
            key = av_key(a, t)
            e = AV.get(key)
            if e and e["state"] in ("done",) and time.time() - e["t"] > 86400:
                e = None
            if e and e["state"] == "error" and time.time() - e["t"] > 600:
                e = None
            if e and e["state"] == "running" and time.time() - e.get("started", e["t"]) > 180:
                e = None            # a stuck check: try again
            if not e:
                e = AV[key] = {"state": "queued", "t": time.time()}
                (AVQ.appendleft if body.get("prio") else AVQ.append)((key, a, t))
                while len(AVQ) > AV_MAXQ:       # drop the oldest plain asks
                    old = AVQ.pop() if body.get("prio") else AVQ.popleft()
                    if AV.get(old[0], {}).get("state") == "queued":
                        AV.pop(old[0], None)
                AVCOND.notify()
            elif e["state"] == "queued" and body.get("prio"):
                for i, x in enumerate(AVQ):
                    if x[0] == key:
                        del AVQ[i]
                        AVQ.appendleft(x)
                        break
            e["seen"] = time.time()
            out[str(it.get("id") or key)] = av_public(e, body.get("detail"))
    return out


# ---------------------------------------------------------------- album + artist
def resolve_refs(t):
    """[m=13814] / [r=13773] are Discogs master/release ids inside bios: swap in the titles (max 4 lookups)."""
    n = [0]

    def sub(m):
        kind, rid = m.group(1), m.group(2)
        if n[0] >= 4:
            return "…"
        n[0] += 1
        path = "masters" if kind == "m" else "releases"
        d = S.cached(f"dt{path}{rid}", lambda: S.discogs.get(f"https://api.discogs.com/{path}/{rid}")) or {}
        return d.get("title") or "…"
    return re.sub(r"\[(m|r)=?(\d+)\]", sub, t or "")


def strip_markup(t):
    t = resolve_refs(t)
    t = re.sub(r"\[(?:a|l|m|r)=([^\]]+)\]", r"\1", t or "")
    t = re.sub(r"\[(?:a|l|m|r)\d+\]", "", t)
    t = re.sub(r"\[/?[biu]\]|\[url=[^\]]*\]|\[/url\]", "", t)
    return t.strip()


def album(qs):
    if not qs.get("id") and qs.get("title"):        # MusicBrainz item: find the matching Discogs master
        d = S.dq({"type": "master", "artist": qs.get("artist", "")[:100], "release_title": qs["title"][:150], "per_page": 10}) or {}
        res = d.get("results", [])
        want = S.norm(qs["title"])
        exact = [r for r in res if S.norm(split_title(r.get("title"))[1]) == want]
        exact.sort(key=lambda r: int(r.get("year") or 9999))
        hit = (exact or res or [None])[0]
        if not hit:
            raise ValueError("Discogs has no tracklist for this one")
        qs = {"kind": "master", "id": hit.get("master_id") or hit["id"]}
    kind = "release" if qs.get("kind") == "release" else "master"
    rid = int(qs["id"])
    d = S.cached(f"dm{kind}{rid}", lambda: S.discogs.get(f"https://api.discogs.com/{kind}s/{rid}")) or {}
    if not d:
        raise ValueError("Discogs didn't answer — try again in a minute")
    artists = [{"id": a.get("id"), "name": clean_name(a.get("name"))} for a in d.get("artists", [])]
    tracks = [{"pos": t.get("position"), "title": t.get("title"), "dur": t.get("duration")} for t in d.get("tracklist", [])
              if t.get("type_", "track") == "track"]
    artist = " & ".join(a["name"] for a in artists)
    return {"kind": kind, "id": rid, "title": d.get("title"), "artist": artist, "artists": artists, "year": d.get("year"),
            "genres": d.get("genres", []), "styles": d.get("styles", []), "tracks": tracks,
            "cover": next((i.get("uri") for i in d.get("images", []) if i.get("uri")), ""),
            "url": d.get("uri") or f"https://www.discogs.com/{kind}/{rid}",
            "versions": d.get("num_for_sale"), "lib": lib_badge(artist, d.get("title"), d.get("year"))}


def find_artist(name):
    d = S.dq({"type": "artist", "q": name, "per_page": 10}) or {}
    res = d.get("results", [])
    nn = S.norm(name)
    exact = [r for r in res if S.norm(clean_name(r.get("title"))) == nn]
    return (exact or res or [None])[0]


def artists(qs):
    d = S.dq({"type": "artist", "q": qs["q"][:100], "per_page": 12}) or {}
    return [{"id": r["id"], "name": clean_name(r.get("title")), "thumb": r.get("thumb") or ""} for r in d.get("results", [])]


def artist(qs):
    aid = qs.get("id")
    if not aid:
        hit = find_artist(qs["name"])
        if not hit:
            raise ValueError(f"Discogs doesn't know “{qs['name']}”")
        aid = hit["id"]
    aid = int(aid)
    a = S.cached(f"da{aid}", lambda: S.discogs.get(f"https://api.discogs.com/artists/{aid}")) or {}
    if not a:
        raise ValueError("Discogs didn't answer — try again in a minute")
    page = max(1, int(qs.get("page") or 1))
    rel = S.cached(f"dar{aid}p{page}", lambda: S.discogs.get(
        f"https://api.discogs.com/artists/{aid}/releases?sort=year&sort_order=asc&per_page=100&page={page}")) or {}
    name = clean_name(a.get("name"))
    disc = []
    for r in rel.get("releases", []):
        fmt = r.get("format") or ""
        disc.append({"kind": r.get("type"), "id": r.get("id"), "title": r.get("title"), "year": r.get("year"),
                     "role": r.get("role"), "artist": clean_name(r.get("artist")), "format": fmt, "label": r.get("label"),
                     "thumb": r.get("thumb") or "",
                     "main": r.get("role") == "Main" and (r.get("type") == "master" or not re.search(r"single|promo|7\"", fmt, re.I)),
                     "lib": lib_badge(name, r.get("title"), r.get("year")) if r.get("role") == "Main" else None})
    mine = [x for x in E.library() if x["kind"] == "music" and S.norm(name) and S.norm(x["name"]).startswith(S.norm(name) + " ")]
    try:
        mbid = mb_artist(aid, name)
    except Exception:
        mbid = None
    return {"id": aid, "mbid": mbid, "name": name, "realname": a.get("realname"), "profile": strip_markup(a.get("profile"))[:2000],
            "image": next((i.get("uri") for i in a.get("images", []) if i.get("uri")), ""),
            "members": [{"id": m["id"], "name": clean_name(m["name"]), "active": m.get("active")} for m in a.get("members", [])],
            "groups": [{"id": m["id"], "name": clean_name(m["name"])} for m in a.get("groups", [])],
            "aliases": [{"id": m["id"], "name": clean_name(m["name"])} for m in a.get("aliases", [])][:10],
            "urls": [u for u in a.get("urls", []) if u.startswith("http")][:6],
            "discography": disc, "page": page, "pages": (rel.get("pagination") or {}).get("pages", 1),
            "library": [{"name": x["name"], "path": x["path"]} for x in mine][:100]}


MB = "https://musicbrainz.org/ws/2"


def mb_artist(discogs_id, name):
    """Discogs artist -> MusicBrainz artist id (exact via MB's url relations, else by name)."""
    d = S.cached(f"mbu{discogs_id}", lambda: S.mb.get(f"{MB}/url?resource=https://www.discogs.com/artist/{discogs_id}&inc=artist-rels&fmt=json"))
    for r in (d or {}).get("relations", []):
        if r.get("artist", {}).get("id"):
            return r["artist"]["id"]
    d = S.cached("mbs" + name, lambda: S.mb.get(f"{MB}/artist?query={urllib.parse.quote('artist:"' + name + '"')}&limit=5&fmt=json"))
    for a in (d or {}).get("artists", []):
        if S.norm(a.get("name")) == S.norm(name) and a.get("score", 0) >= 90:
            return a["id"]
    return None


def discog(qs):
    """MusicBrainz release groups: real Album / EP / Single / Live / Compilation types + Cover Art Archive covers."""
    mbid = qs["mbid"]
    if not re.fullmatch(r"[0-9a-f-]{36}", mbid):
        raise ValueError("bad id")
    types = qs.get("types") or "album"
    if types not in ("album", "ep|single", "ep", "single"):
        types = "album"
    out, offset = [], 0
    for _ in range(4):
        d = S.cached(f"mbrg{mbid}{types}{offset}", lambda: S.mb.get(
            f"{MB}/release-group?artist={mbid}&type={urllib.parse.quote(types)}&limit=100&offset={offset}&fmt=json")) or {}
        rgs = d.get("release-groups", [])
        out += rgs
        offset += 100
        if not rgs or offset >= d.get("release-group-count", 0):
            break
    name = qs.get("name", "")
    items = []
    for r in out:
        sec = r.get("secondary-types") or []
        y = (r.get("first-release-date") or "")[:4]
        group = ("live" if "Live" in sec else "comp" if "Compilation" in sec else "other" if sec else
                 {"Album": "studio", "EP": "ep", "Single": "single"}.get(r.get("primary-type"), "other"))
        items.append({"mbid": r["id"], "title": r.get("title"), "year": int(y) if y.isdigit() else None, "type": r.get("primary-type"),
                      "sec": sec, "group": group, "cover": f"https://coverartarchive.org/release-group/{r['id']}/front-250",
                      "lib": lib_badge(name, r.get("title"), y) if name else None})
    items.sort(key=lambda x: (x["year"] or 9999, x["title"] or ""))
    return {"items": items}


# ---------------------------------------------------------------- your library
def library(qs):
    items = []
    for x in E.library():
        if x["kind"] != "music" or not x["path"].startswith("music/"):
            continue
        a, sep, rest = x["name"].partition(" - ")
        m = re.search(r"\((\d{4})\)", rest)
        items.append({"artist": a if sep else "", "album": re.sub(r"\s*\(\d{4}\).*$", "", rest) if sep else x["name"],
                      "year": int(m.group(1)) if m else None, "name": x["name"], "path": x["path"]})
    if qs.get("decade"):
        d = int(qs["decade"])
        items = [i for i in items if i["year"] and d <= i["year"] <= d + 9]
    f = FMT.get(qs.get("fmt") or "")
    if f and f[2]:
        rx = re.compile(f[4], re.I)
        items = [i for i in items if rx.search(i["name"])]
    if qs.get("q"):
        ql = S.norm(qs["q"])
        items = [i for i in items if ql in S.norm(i["name"])]
    counts = {}
    for i in items:
        if i["artist"]:
            counts[i["artist"]] = counts.get(i["artist"], 0) + 1
    items.sort(key=lambda i: (i["artist"].lower(), i["year"] or 0))
    return {"albums": items[:1000], "total": len(items),
            "artists": [{"name": k, "n": v} for k, v in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0].lower()))]}


# ---------------------------------------------------------------- covers (Deezer, no key needed)
_covers = {"map": None, "lock": threading.Lock(), "dirty": 0, "fails": 0, "down_until": 0}
deezer = None


def _cover_map():
    if _covers["map"] is None:
        old = time.time() - 7 * 86400
        _covers["map"] = {k: v for k, v in E._load("covers.json", {}).items()
                          if not (v.startswith("miss:") and float(v[5:] or 0) < old)}
    return _covers["map"]


def cover(qs):
    a, t = (qs.get("a") or "")[:120], (qs.get("t") or "")[:160]
    key = S.norm(a) + "|" + S.norm(t)
    with _covers["lock"]:
        m = _cover_map()
        hit = m.get(key)
        if hit and not hit.startswith("miss:"):
            return hit
        if hit and time.time() - float(hit[5:]) < 7 * 86400:
            return ""
    if time.time() < _covers["down_until"]:
        return ""                   # Deezer unreachable a moment ago: don't queue more lookups behind it
    url, failed = "", False
    strip = lambda x: re.sub(r"\s*[\(\[][^\)\]]*(remaster|edition|deluxe|version|mono|stereo|anniversary|expanded|bonus)[^\)\]]*[\)\]]", "", x or "", flags=re.I).strip()
    clean_t = strip(t)
    qa, qt = a.replace('"', " "), clean_t.replace('"', " ")
    for q in ([f'artist:"{qa}" album:"{qt}"', f"{a} {clean_t}"] if a else [clean_t]):
        d = deezer.get("https://api.deezer.com/search/album?" + urllib.parse.urlencode({"q": q, "limit": 5}))
        if d is None:               # network/API failure, not "no such album"
            failed = True
            _covers["fails"] += 1
            if _covers["fails"] >= 5:
                _covers["down_until"], _covers["fails"] = time.time() + 60, 0
            break
        _covers["fails"] = 0
        for r in d.get("data", []):
            if S.ratio(S.norm(strip(r.get("title"))), S.norm(clean_t)) >= 0.7 and (not a or S.ratio(S.norm(r.get("artist", {}).get("name")), S.norm(a)) >= 0.6
                                                                              or a.lower().startswith("various")):
                url = r.get("cover_medium") or r.get("cover") or ""
                break
        if url:
            break
    if failed and not url:
        return ""                   # not remembered: next time it is tried again
    with _covers["lock"]:
        m = _cover_map()
        m[key] = url or f"miss:{time.time():.0f}"
        _covers["dirty"] += 1
        if _covers["dirty"] >= 10:
            _covers["dirty"] = 0
            snap = dict(m)
            threading.Thread(target=E._save, args=("covers.json", snap), daemon=True).start()
    return url


# ---------------------------------------------------------------- original pressing finder
def _master_of(qs):
    """Discogs master id for an album sheet (master / release / MusicBrainz item)."""
    if qs.get("kind") == "master" and qs.get("id"):
        return int(qs["id"]), None
    if qs.get("kind") == "release" and qs.get("id"):
        rel = S.discogs_release(int(qs["id"])) or {}
        return rel.get("master_id") or None, rel
    d = S.dq({"type": "master", "artist": (qs.get("artist") or "")[:100], "release_title": (qs.get("title") or "")[:150], "per_page": 10}) or {}
    res = d.get("results", [])
    want = S.norm(qs.get("title") or "")
    exact = [r for r in res if S.norm(split_title(r.get("title"))[1]) == want]
    exact.sort(key=lambda r: int(r.get("year") or 9999))
    hit = (exact or res or [None])[0]
    return (hit.get("master_id") or hit.get("id")) if hit else None, None


BAD_FMT = re.compile(r"\b(unofficial|reissue|repress|remastered|test pressing)\b", re.I)


def original(qs):
    """Earliest pressings of an album on Discogs (per country), plus later catalog numbers, so the
    album sheet can rank copies by how likely they are to be the original pressing."""
    fmt = qs.get("fmt") if qs.get("fmt") in FMT else None
    dfmt = FMT[fmt][2] if fmt else None
    mid, rel = _master_of(qs)
    if not mid:
        if rel:      # a release without a master is its own (only) pressing
            p = S.pressing_from_release(rel)
            return {"first_year": rel.get("year") or None, "originals": [{k: p[k] for k in ("country", "year", "catno", "label", "formats")}],
                    "later": [], "master": None, "fmt": fmt}
        raise ValueError("Discogs doesn't know this album")

    def get(order):
        params = {"per_page": 100, "sort": "released", "sort_order": order}
        if dfmt:
            params["format"] = dfmt
        return lambda: S.discogs.get(f"https://api.discogs.com/masters/{mid}/versions?" + urllib.parse.urlencode(params))
    res = S.cached(f"mvo{mid}{dfmt}", get("asc")) or {}
    newest = S.cached(f"mvn{mid}{dfmt}", get("desc")) or {} if res.get("pagination", {}).get("items", 0) > 100 else {}
    vs = []
    for v in res.get("versions", []) + newest.get("versions", []):
        m = re.match(r"(\d{4})", v.get("released") or "")
        if not m or int(m.group(1)) < 1900:
            continue
        c = (v.get("stats") or {}).get("community") or {}
        vs.append({"year": int(m.group(1)), "date": v.get("released") or "", "country": v.get("country") or "", "catno": (v.get("catno") or "").strip(),
                   "label": (v.get("label") or "").strip(), "format": v.get("format") or "", "have": c.get("in_collection", 0),
                   "id": v.get("id")})
    official = [v for v in vs if not BAD_FMT.search(v["format"])]
    if not official:
        return {"first_year": None, "originals": [], "later": [], "master": mid, "fmt": fmt}
    first = min(v["year"] for v in official)
    # per country: its earliest pressing, if it came out within a year of the very first one
    by_c = {}
    for v in official:
        if v["year"] <= first + 1:
            by_c.setdefault(v["country"], []).append(v)
    origs = []
    for c, lst in by_c.items():
        y0 = min(v["year"] for v in lst)
        origs += [v for v in lst if v["year"] == y0]
    origs.sort(key=lambda v: (v["year"], -v["have"]))
    seen, uniq = set(), []
    for v in origs:                     # one line per country + catalog number (Discogs lists many variants)
        k = (v["country"], S.norm(v["catno"].split(",")[0]))
        if k not in seen:
            seen.add(k)
            uniq.append(v)
    origs = sorted(uniq, key=lambda v: -v["have"])
    for v in origs:
        v["catnos"] = [c.strip() for c in v["catno"].split(",") if c.strip() and c.strip().lower() != "none"]
    # "the" original: the earliest dated first-year pressing (ties: the most collected); a bare year sorts last
    def when(v):
        d = v["date"] if re.fullmatch(r"\d{4}-\d\d-\d\d", v["date"] or "") and not v["date"].endswith("-00") else (v["date"][:7] + "-31" if re.fullmatch(r"\d{4}-\d\d.*", v["date"] or "") and v["date"][5:7] != "00" else f"{v['year']}-12-32")
        return (d, -v["have"])
    primary = min(origs, key=when) if origs else None
    # group the same-year pressings by catalog number: "EPC 85930 - UK, Europe, Netherlands"
    groups = {}
    for v in origs:
        k = S.norm(v["catnos"][0]) if v["catnos"] else v["country"]
        g = groups.setdefault(k, {"catno": v["catnos"][0] if v["catnos"] else "", "label": v["label"], "format": v["format"],
                                  "year": v["year"], "countries": [], "have": 0})
        if v["country"] and v["country"] not in g["countries"]:
            g["countries"].append(v["country"])
        g["have"] += v["have"]
    groups = sorted(groups.values(), key=lambda g: -g["have"])
    oc = {S.norm(c) for v in origs for c in v["catnos"]}
    later = []
    for v in vs:
        for c in [c.strip() for c in v["catno"].split(",")]:
            if v["year"] > first + 1 and c and S.norm(c) not in oc and c.lower() != "none" and c not in [x["catno"] for x in later]:
                later.append({"year": v["year"], "catno": c, "country": v["country"]})
    return {"first_year": first, "master": mid, "fmt": fmt, "versions": res.get("pagination", {}).get("items", len(vs)),
            "originals": [{k: v[k] for k in ("year", "date", "country", "catno", "catnos", "label", "format", "have")} for v in origs[:20]],
            "primary": primary and {k: primary[k] for k in ("year", "date", "country", "catnos", "label", "format", "have")},
            "groups": groups[:6],
            "later": later[:80]}


def drq(qs):
    """Resolve a free-text music query ("fleetwood mac rumours flac") to artist + album for the DR lookup."""
    words = re.findall(r"[^\s]+", qs.get("q", ""))[:12]
    _fmt, _q, words, _n = S.detect_format(words)
    _c, _o, words, _n = S.detect_modifiers(words)
    words = [w for w in words if not re.fullmatch(r"(19|20)\d\d|24[- ]?bit|hi-?res|lossless|flac|mp3|\d+khz", w.lower())]
    if len(words) < 2:
        return {}
    sp = S.pick_artist_split(words)
    if not sp or not sp[1]:
        return {}
    return {"artist": sp[0], "title": " ".join(sp[1])}


def dr(qs):
    import dr as drmod
    return drmod.lookup(qs.get("artist", ""), qs.get("title", ""), S.cached)


def drartist(qs):
    """every DR-database edition of an artist (search results are matched album by album in the app)"""
    import dr as drmod
    a = (qs.get("artist") or "").strip()
    if not a:
        return {"rows": []}
    data = S.cached("dr:" + a.lower(), lambda: drmod.artist_entries(a))
    an = re.sub(r"[^a-z0-9]+", " ", a.lower()).strip()
    rows = [dict(r, url=f"{drmod.BASE}/album/view/{r['id']}") for r in data["rows"]
            if an in re.sub(r"[^a-z0-9]+", " ", r["artist"].lower()) or re.sub(r"[^a-z0-9]+", " ", r["artist"].lower()).strip() in an]
    return {"artist": a, "rows": rows, "artist_url": f"{drmod.BASE}/?artist={urllib.parse.quote(a)}"}


ROUTES = {"facets": lambda qs: facets(), "catalog": catalog, "torrents": torrents, "album": album, "artist": artist,
          "artists": artists, "library": library, "discog": discog, "slsk": slsk,
          "original": original, "dr": dr, "drq": drq, "drartist": drartist}


def handle(sub, qs):
    if sub == "cover":
        u = cover(qs)
        return (302, {"location": u}) if u else (404, {"error": "no cover"})
    fn = ROUTES.get(sub)
    if not fn:
        return 404, {"error": "not found"}
    return 200, fn(qs)


def bind(server_module, engine_module):
    global S, E
    global deezer
    S, E = server_module, engine_module
    deezer = S.RateLimited(0.15)     # Deezer allows 50 requests / 5 s
    start_workers()
