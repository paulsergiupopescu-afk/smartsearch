"""Cassette shelf: every cassette rip we can see — the Soulseek tape catalog (tape-harvest.py, every 2 h) plus a torrent crawl.

2026-11-27. Research (Jackett + Soulseek sweeps): Soulseek is the big one (tape-catalog.json: ~14k folders from ~4.4k users,
~8k lossless); RuTracker ("[cassette rip]", "[MC]", "кассета", mostly lossless); Archive.org (airchecks, home mixtapes);
KAT / ExtraTorrent / 52BT mostly mirror RuTracker. Noise to drop: albums merely named "…Cassette…", language courses,
audiobooks, radio plays.
Too many albums to ship at once: the page asks for one filtered, sorted page at a time.
Routes (under /api/x/tape/, auth checked by server.py):
  GET  shelf?q&genre&decade&dig&src&deck&hide&sort&page   -> {total, page, pages, albums, stats, t, building, stage}
  POST refresh                                              -> crawl torrents now (Soulseek catalog reloads by itself)
"""
import json, os, re, threading, time
import reel as R          # parsers shared with the reel shelf (titles, folders, genres, digital format, codec)

S = None
E = None
CATALOG = os.path.join(os.environ.get("DATA_DIR", "/data"), "tape-catalog.json")
TTL = 12 * 3600
PAGE = 60
SHELF = {"t": 0, "cat_mt": 0, "building": False, "stage": "", "albums": [], "stats": {}, "torrents": [], "errors": []}
LOCK = threading.Lock()

# ---------------------------------------------------------------- detection
STRONG = re.compile(r"(?i)cassette[\s_.-]*(rip|ripped|transfer|transferred|digiti[sz]ed|capture|dub)|tape[\s_.-]*(rip|ripped|transfer|"
                    r"transferred|digiti[sz]ed|capture)|(rip|ripped|transfer(red)?|digiti[sz]ed|recorded|captured)\s+(from|of|off)\s+"
                    r"(an?\s+|the\s+|my\s+|original\s+)?(tape|cassette|mc)\b|\[\s*(mc|cassette|k7|tape)\s*\]|\(\s*(mc|cassette|k7|tape)\s*\)|"
                    r"\bmc[\s_-]*rip\b|(?<!!)\bk7\b(?!\s*records)|кассет|\bnakamichi\b|\bdragon\b.{0,20}(deck|rip)|\btype[\s-]*(ii|iv|2|4)\b|\bdolby[\s-]*[bcs]\b|"
                    r"\bkassetten?\b|\bcasete\b|\bcaseta\b|, mc,|\bmc,\s")
WEAK = re.compile(r"(?i)\bcassettes?\b|\bcasettes?\b|\bcassete\b|\btapes?\b")
NOT = re.compile(r"(?i)\b(vinyl|vinil|lp[\s-]?rip|needle[\s-]?drop|sacd|web[\s-]?(dl|rip)?|itunes|spotify|deezer|tidal|qobuz|bandcamp|"
                 r"hdtracks|cd[\s-]?rip|cdda|eac|xld|reel|r2r|ips)\b")
SPOKEN = re.compile(r"(?i)\b(audio[\s-]?books?|m4b|unabridged|abridged|narrated|read by|how to|pronounc\w*|lessons?|course|learn\w*|"
                    r"language|bbc radio|radio (play|drama|show)|sermon|lecture|meditation|hypnosis|self[\s-]help|epub|pdf)\b")
TITLE_ONLY = re.compile(r"(?i)\b(super cassette|cassette demos?|borro cassette|cassette (single|culture)|basement tapes|mix ?tapes?\b(?!.*rip))")


def is_cassette(text, strict=True):
    """strict (torrents): needs rip evidence; folders from the tape catalog already passed tape-harvest's own check."""
    t = text or ""
    if SPOKEN.search(t) or (NOT.search(t) and not STRONG.search(t)):
        return False
    if STRONG.search(t):
        return True
    if strict:
        return False
    return bool(WEAK.search(t)) and not TITLE_ONLY.search(t)


DECKS = [("Nakamichi Dragon", r"nakamichi\W*dragon|\bdragon\b"), ("Nakamichi", r"nakamichi|\bcr-?7\b|\bzx-?\d"), ("TEAC", r"\bteac\b"),
         ("Tascam", r"tascam"), ("Sony", r"\bsony\b|\btc-?k?\d"), ("Technics", r"technics|\brs-?b"), ("Pioneer", r"pioneer|\bct-?\w*\d"),
         ("Denon", r"denon|\bdr-?m"), ("Aiwa", r"aiwa"), ("Akai", r"akai|\bgx-?\d"), ("Yamaha", r"yamaha|\bkx-?\d"),
         ("Revox", r"revox|\bb215"), ("Marantz", r"marantz"), ("Onkyo", r"onkyo"), ("JVC", r"\bjvc\b"), ("Walkman", r"walkman")]
DECK_RX = [(n, re.compile(r, re.I)) for n, r in DECKS]


def deck_of(text):
    return next((n for n, rx in DECK_RX if rx.search(text or "")), None)


def tape_type(text):
    m = re.search(r"(?i)\btype[\s-]*(iv|ii|i|4|2|1)\b|\b(chrome|cro2|metal|ferro|fe2o3)\b", text or "")
    if not m:
        return None
    v = (m.group(1) or m.group(2)).lower()
    return {"i": "Type I", "1": "Type I", "ferro": "Type I", "fe2o3": "Type I", "ii": "Type II", "2": "Type II", "chrome": "Type II",
            "cro2": "Type II", "iv": "Type IV", "4": "Type IV", "metal": "Type IV"}[v]


def nr_of(text):
    m = re.search(r"(?i)\bdolby[\s-]*(b|c|s|hx(?:\s?pro)?)\b|\bdbx\b|\bno[\s-]*(nr|dolby)\b", text or "")
    if not m:
        return None
    if m.group(0).lower() == "dbx":
        return "dbx"
    return f"Dolby {m.group(1).upper()}" if m.group(1) else "No NR"


def extras(c, text):
    c.update(deck=deck_of(text), tape=tape_type(text), nr=nr_of(text))
    return c


# ---------------------------------------------------------------- Soulseek: the harvested tape catalog
def _bitrate_dig(files):
    bd = next((f for f in files if (f.get("bitDepth") or 0) >= 16 and f.get("sampleRate")), None)
    if bd:
        return f"{bd['bitDepth']}/{round(bd['sampleRate'] / 1000)}"
    br = [f.get("bitRate") for f in files if f.get("bitRate")]
    return f"MP3 {max(set(br), key=br.count)}" if br else None


def catalog_copies():
    try:
        d = json.load(open(CATALOG)).get("users", {})
    except Exception as e:
        SHELF["errors"].append(f"tape catalog: {e}"[:160])
        return []
    out = []
    for user, rec in d.items():
        folders = {}
        for fn, v in rec.get("files", {}).items():
            dn, _, base = fn.rpartition("\\")
            folders.setdefault(dn, []).append({"filename": fn, "size": v[0], "bitDepth": v[1], "sampleRate": v[2], "length": v[3],
                                               "bitRate": v[4] if len(v) > 4 else None})
        for dn, files in folders.items():
            if len(files) < 3 or not is_cassette(dn, strict=False):
                continue
            exts = {f["filename"].rpartition(".")[2].lower() for f in files}
            p = R.parse_folder(dn)
            if not p["album"]:
                continue
            if not STRONG.search(dn):          # only a bare "cassette/tape" word: it must not be part of the album or artist name
                rest = dn
                for x in (p["album"], p["artist"]):
                    if x:
                        rest = re.sub(re.escape(x), " ", rest, flags=re.I)
                if not WEAK.search(rest) or TITLE_ONLY.search(dn):
                    continue
            dig = R.digital_of(dn) or ("DSD" if exts & {"dsf", "dff"} else _bitrate_dig(files))
            c = {"src": "slsk", "where": "Soulseek", "user": user, "raw": [x for x in dn.split("\\") if x][-1], "path": dn,
                 "size": sum(f["size"] or 0 for f in files), "files": len(files), "slot": bool(rec.get("slot")), "queue": rec.get("queue") or 0,
                 "seen": rec.get("seen"), "ref": "s:" + json.dumps([user, dn, None]), "digital": dig, "codec": R.codec_of(dn, exts),
                 "artist": p["artist"], "album": p["album"], "year": p["year"], "genres": R.genres_of(dn), "label": R.label_of(p["notes"])}
            out.append(extras(c, dn))
    return out


# ---------------------------------------------------------------- torrents
TOR_ALL = ["cassette rip", "tape rip", "[MC]", "MC rip", "кассета", "cassette flac", "Nakamichi", "Dragon cassette", "K7",
           "cassette lossless", "(Cassette)", "[Cassette]", "Kassette", "cassette 24bit", "tape rip flac", "type II cassette", "Dolby B"]
TOR_RT = (["cassette rip " + g for g in ("rock", "pop", "jazz", "metal", "punk", "hip hop", "electronic", "folk", "blues", "soul", "disco",
                                        "reggae", "classical", "soundtrack", "new wave", "synthpop", "industrial", "ambient", "chanson")]
          + ["[MC] " + g for g in ("Rock", "Pop", "Jazz", "Metal", "Electronic", "Hip-Hop", "Folk", "Estrada")]
          + ["кассета " + g for g in ("рок", "поп", "джаз", "эстрада", "шансон")])


def _torrent_copies(q, trackers=None):
    try:
        res, _ = E.fan_out(q, [3000], trackers, deadline=35)
    except Exception as e:
        SHELF["errors"].append(f"{q}: {e}"[:160])
        return []
    out = []
    for r in res:
        t = r.get("Title") or ""
        if r.get("TrackerId") in E.PRIVATE_IX or not is_cassette(t) or TITLE_ONLY.search(t):
            continue
        if (r.get("Tracker") or "").lower().startswith("internet archive") and not R.AUDIO_EVID.search(t):
            continue
        it = E.torrent_item(r)
        if it["cat"] not in ("music", "other"):
            continue
        p = R.parse_torrent_title(t)
        c = {"src": "torrent", "where": it.get("tracker") or "Torrent", "raw": t, "size": it.get("size") or 0, "seeders": it.get("seeders") or 0,
             "date": it.get("date"), "details": it.get("details"), "ref": it.get("ref"), "_link": r.get("MagnetUri") or r.get("Link"),
             "digital": R.digital_of(t) or (re.search(r"(?i)(320|256|192|128|v0|v2)\s*(kbps)?", t) and "MP3"), "codec": R.codec_of(p["codec_part"] or t),
             "artist": p["artist"], "album": p["album"], "year": p["year"] or it.get("year"),
             "genres": R.genres_of(p["genres_raw"]) or R.genres_of(t), "label": R.label_of(p["notes"] + p["tags"])}
        if c["album"]:
            out.append(extras(c, t))
    return out


def crawl_torrents():
    from concurrent.futures import ThreadPoolExecutor
    steps = [(q, None) for q in TOR_ALL] + [(q, ["rutracker"]) for q in TOR_RT]
    done, copies = [0], []

    def one(st):
        r = _torrent_copies(*st)
        done[0] += 1
        SHELF["stage"] = f"torrent sites: {done[0]}/{len(steps)} searches done"
        return r
    with ThreadPoolExecutor(4) as ex:
        for r in ex.map(one, steps):
            copies += r
    return copies


# ---------------------------------------------------------------- albums + stats
def lossless(c):
    return R.lossless(c) or bool(re.search(r"(?i)flac|wav|ape|wv|alac|aiff|lossless", (c.get("codec") or "") + " " + c.get("raw", "")))


def dig_kind(d):
    if not d:
        return "not stated"
    if d.startswith("DSD"):
        return "DSD"
    if d.startswith("MP3") or d == "MP3":
        return "MP3"
    return "24-bit" if d.split("/")[0] in ("24", "32") else "16-bit"


def group(copies):
    albums = {}
    seen = set()
    for c in copies:
        sig = (c["src"], c.get("_link") or c.get("ref"))
        if sig in seen:
            continue
        seen.add(sig)
        k = R.akey(c["artist"], c["album"])
        a = albums.get(k)
        if not a:
            a = albums[k] = {"key": k, "artist": c["artist"] or "", "album": c["album"], "year": c.get("year"), "genres": [], "copies": []}
        a["copies"].append(c)
        a["year"] = a["year"] or c.get("year")
        a["artist"] = a["artist"] or c["artist"]
        for g in c.get("genres") or []:
            if g not in a["genres"]:
                a["genres"].append(g)
    out = []
    for a in albums.values():
        cs = a["copies"]
        cs.sort(key=lambda c: (-int(lossless(c)), -((c.get("seeders") or 0) + (4 if c.get("slot") else 0))))
        a["lossless"] = any(lossless(c) for c in cs)
        a["digital"] = sorted({dig_kind(c.get("digital")) for c in cs})
        a["sources"] = sorted({"RuTracker" if (c.get("where") or "").lower().startswith("rutracker") else
                               "Soulseek" if c["src"] == "slsk" else "Other trackers" for c in cs})
        a["decks"] = sorted({c["deck"] for c in cs if c.get("deck")})
        a["tapes"] = sorted({c["tape"] for c in cs if c.get("tape")})
        a["nr"] = sorted({c["nr"] for c in cs if c.get("nr")})
        a["seeders"] = max([c.get("seeders") or 0 for c in cs] or [0])
        a["free"] = any(c.get("slot") for c in cs)
        a["newest"] = max([c.get("date") or "" for c in cs] or [""])
        a["genre"] = a["genres"][0] if a["genres"] else "Other"
        a["decade"] = f"{a['year'] // 10 * 10}s" if a.get("year") and 1900 < a["year"] < 2100 else "unknown"
        out.append(a)
    return out


def count(albums, fn):
    d = {}
    for a in albums:
        for v in fn(a):
            d[v] = d.get(v, 0) + 1
    return sorted(d.items(), key=lambda kv: -kv[1])


def stats(albums):
    dec = count(albums, lambda a: [a["decade"]])
    dec.sort(key=lambda kv: (kv[0] == "unknown", kv[0]))
    return {"albums": len(albums), "copies": sum(len(a["copies"]) for a in albums), "lossless": sum(1 for a in albums if a["lossless"]),
            "have": sum(1 for a in albums if a.get("have")), "genre": count(albums, lambda a: [a["genre"]]), "decade": dec,
            "digital": count(albums, lambda a: a["digital"]), "source": count(albums, lambda a: a["sources"]),
            "deck": count(albums, lambda a: a["decks"] or ["not stated"]),
            "users": len({c["user"] for a in albums for c in a["copies"] if c["src"] == "slsk"})}


def rebuild(torrents=None):
    """Regroup Soulseek catalog + last torrent crawl; cheap enough to run whenever the catalog file changes."""
    SHELF["stage"] = "reading the Soulseek tape catalog"
    try:
        mt = os.path.getmtime(CATALOG)
    except OSError:
        mt = 0
    copies = catalog_copies() + (torrents if torrents is not None else SHELF["torrents"])
    albums = group(copies)
    SHELF["stage"] = "checking your library"
    for a in albums:
        hit = None
        try:
            hit = E.in_library(f"{a['artist']} {a['album']}", a.get("year"), "music") if a["artist"] else None
        except Exception:
            pass
        a["have"] = {"name": hit["name"], "cass": bool(re.search(r"(?i)cassette|\bmc\b|tape", hit["name"]))} if hit else None
        a["_s"] = S.norm(f"{a['artist']} {a['album']} " + " ".join(c.get("raw", "") for c in a["copies"][:3]))
    with LOCK:
        SHELF.update(albums=albums, stats=stats(albums), cat_mt=mt, stage="")
    print(f"cassette shelf: {len(albums)} albums from {len(copies)} copies", flush=True)


def build(full=True):
    with LOCK:
        if SHELF["building"]:
            return False
        SHELF["building"] = True
        SHELF["errors"] = []
    try:
        if full:
            tor = crawl_torrents()
            SHELF["torrents"] = tor
            SHELF["t"] = time.time()
            E._save("tape-shelf-torrents.json", {"t": SHELF["t"], "copies": tor})
        rebuild()
        return True
    finally:
        SHELF["building"] = False
        SHELF["stage"] = ""


def loop():
    d = E._load("tape-shelf-torrents.json", {})
    tor = d.get("copies") or []
    for c in tor:      # Jackett links stay server-side: fresh tokens after a restart
        if c.get("_link"):
            c["ref"] = "t:" + E.link_token(c["_link"])
    SHELF.update(torrents=tor, t=d.get("t", 0))
    time.sleep(60)
    while True:
        try:
            stale = time.time() - SHELF["t"] > TTL
            try:
                cat_changed = os.path.getmtime(CATALOG) != SHELF["cat_mt"]
            except OSError:
                cat_changed = False
            if stale and not SHELF["albums"]:
                build(full=False)          # Soulseek catalog first: the page has something to show in a minute
                build(full=True)
            elif stale:
                build(full=True)
            elif cat_changed or not SHELF["albums"]:
                build(full=False)
        except Exception as e:
            import traceback; traceback.print_exc()
            print("cassette shelf failed", e, flush=True)
        time.sleep(300)


# ---------------------------------------------------------------- view
SORTS = {
    "available": lambda a: -(a["seeders"] + (5 if a["free"] else 0) + len(a["copies"])),
    "copies": lambda a: -len(a["copies"]),
    "newest": lambda a: tuple(-ord(ch) for ch in (a["newest"] or "")[:19]) or (0,),
    "year": lambda a: a.get("year") or 9999,
    "az": lambda a: (a["artist"] or "~").lower() + a["album"].lower(),
}


def shelf(qs):
    f = {k: (qs.get(k) or "").strip() for k in ("q", "genre", "decade", "dig", "src", "deck")}
    hide = qs.get("hide") == "1"
    ll = qs.get("ll") == "1"
    words = S.norm(f["q"]).split()
    out = []
    for a in SHELF["albums"]:
        if f["genre"] and a["genre"] != f["genre"]:
            continue
        if f["decade"] and a["decade"] != f["decade"]:
            continue
        if f["dig"] and f["dig"] not in a["digital"]:
            continue
        if f["src"] and f["src"] not in a["sources"]:
            continue
        if f["deck"] and f["deck"] not in (a["decks"] or ["not stated"]):
            continue
        if hide and a.get("have"):
            continue
        if ll and not a["lossless"]:
            continue
        if words and not all(w in a["_s"] for w in words):
            continue
        out.append(a)
    sort = qs.get("sort") if qs.get("sort") in SORTS else "available"
    if sort == "newest":
        out.sort(key=lambda a: a["newest"] or "", reverse=True)
    else:
        out.sort(key=SORTS[sort])
    page = max(1, int(qs.get("page") or 1))
    pages = max(1, -(-len(out) // PAGE))
    sl = out[(page - 1) * PAGE: page * PAGE]
    view = [{k: v for k, v in a.items() if not k.startswith("_") and k != "copies"} |
            {"copies": [{k: v for k, v in c.items() if not k.startswith("_")} for c in a["copies"][:12]], "ncopies": len(a["copies"])}
            for a in sl]
    import want
    return {"total": len(out), "page": page, "pages": pages, "albums": view, "stats": SHELF["stats"], "t": SHELF["t"],
            "cat_t": SHELF["cat_mt"], "building": SHELF["building"], "stage": SHELF["stage"], "errors": SHELF["errors"][-4:],
            "filtered": bool(any(f.values()) or hide or ll), "wanted": want.view("cassette")["items"]}


def handle_get(sub, qs):
    if sub == "shelf":
        return 200, shelf(qs)
    return 404, {"error": "not found"}


def handle_post(sub, body):
    if sub == "refresh":
        if SHELF["building"]:
            return 200, {"ok": True, "already": True}
        threading.Thread(target=build, daemon=True).start()
        return 200, {"ok": True}
    return 404, {"error": "not found"}


def bind(server_module, engine_module):
    global S, E
    S, E = server_module, engine_module
    threading.Thread(target=loop, daemon=True).start()
