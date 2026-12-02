"""Japan: Japanese pressings (Japan CD, SHM-CD, Blu-spec CD, UHQCD, K2HD, Japan SACD, Japan vinyl with OBI) that exist
right now on the torrent sites and Soulseek, as a Media Hub shelf.
Built like reel.py (same parsers, grouping and copy sheet).

Routes (under /api/x/japan/, auth checked by server.py):
  GET  shelf      albums + stats + crawl state
  POST refresh    start a crawl now
"""
import re, threading, time

import reel

S = None   # server module
E = None   # engine module

# ---------------------------------------------------------------- detection
# Japanese label catalog prefixes (CBS/Sony, Toshiba-EMI, Victor, Warner-Pioneer, Polydor, Universal, Epic/Sony, King, Teichiku …)
CATPFX = (r"ESCA|ESCB|ESCL|ESCK|ESCC|SRCS|SRCL|SICP|SICX|SICC|SICL|SIGP|MHCP|MHCL|EICP|TOCP|TOCT|TOCJ|TOGP|TYCP|TYCX|VICP|VICL|"
          r"VICJ|VDP|VDR|WPCR|WPCP|WPCL|WMC5|WMC4|20P2|32XB|32XD|35XD|38XD|28AP|25AP|30AP|35AP|25DP|28DP|30DP|32DP|35DP|"
          r"38DP|25.8P|32.8P|CP32|CP35|CP28|CP25|CSCS|CSCL|POCP|POCD|POCM|POCY|POCJ|POLD|PHCR|PHCP|PHCA|P33P|P35P|P58P|UICY|UICP|"
          r"UICJ|UIGY|UICE|UCCU|UCCO|UCCD|UPCH|UPCY|AMCY|AMCE|AMCX|AMJY|COCY|COCB|COCP|COCA|KICP|KICS|KICJ|KICC|TECX|TECW|TECP|"
          r"BVCP|BVCM|BVCA|BVCJ|ALCA|ALCB|PCCY|PCCA|PICP|PSCR|PSCW|FHCP|MVCZ|MVCE|MVCG|MVCM|ZACL|AVCD|ECJP|ECPB|"
          r"SOPM|SOPN|25AH|30AH|32AH|35AH|20AP|20AH|25PP|28PP|30PP|18AP|23AP|ECPM|SJX|SMJ|RJL")
CAT_RX = re.compile(r"(?<![A-Za-z0-9])(?:" + CATPFX + r")[\s.-]?\d{3,5}(?:[~/-]\d{1,3})?(?![A-Za-z0-9])", re.I)
# strong words: say "Japanese edition" by themselves
JP_WORDS = re.compile(r"(?i)(?<![a-z])(japan(?:ese)?(?:[\s_-]*(?:press(?:ing)?|edition|issue|release|import|cd|lp|vinyl|sacd|1st|first|orig(?:inal)?|"
                      r"remaster(?:ed)?|mini[\s_-]?lp|paper[\s_-]?sleeve))?|(?<![a-z0-9])jp(?:n)?(?![a-z0-9])|jpn|nippon|"
                      r"shm[\s_-]?(?:cd|sacd)|blu[\s_-]?spec(?:[\s_-]?cd\d?)?|uhq[\s_-]?cd|k2[\s_-]?hd|k2hd|hqcd|platinum[\s_-]?shm|"
                      r"(?:w(?:ith)?[\s_/-]+)?obi(?![a-z])|mini[\s_-]?lp[\s_-]?(?:cd|sleeve)|paper[\s_-]?sleeve|帯|日本盤|国内盤)")
# looks Japanese but is not a pressing: the band Japan, "Live in Japan", "Made in Japan", "Japan Tour", Kobe/Tokyo concert titles
JP_NOT = re.compile(r"(?i)(?:^|[\\/\]\)]\s*)japan\s+[-–]|david sylvian|(?:live|made|tour|concert|recorded|alive|budokan)\s+in\s+japan|"
                    r"japan\s+(?:tour|live|concert)|\bjapanese\s+(?:breakfast|house|garden|tea|whisky)\b|big in japan|turning japanese|"
                    r"\bobi[\s_-]?wan\b|\bjp\s?(?:eg|e?g)\b|\bjpe?g\b")


def is_japan(text):
    t = JP_NOT.sub(" ", text or "")
    return bool(JP_WORDS.search(t) or CAT_RX.search(t))


def fmt_of(text):
    t = (text or "").lower()
    if re.search(r"shm[\s_-]?sacd", t): return "SHM-SACD"
    if re.search(r"(?<![a-z])sacd|dsd\d*|\.dsf|\.dff", t): return "SACD"
    if re.search(r"platinum[\s_-]?shm|shm[\s_-]?cd|(?<![a-z])shm(?![a-z])", t): return "SHM-CD"
    if re.search(r"blu[\s_-]?spec", t): return "Blu-spec CD"
    if re.search(r"uhq[\s_-]?cd", t): return "UHQCD"
    if re.search(r"k2[\s_-]?hd|k2hd|(?<![a-z])xrcd", t): return "K2HD / XRCD"
    if re.search(r"(?<![a-z])(vinyl|lp|12\"|needle[\s_-]?drop|vinyl[\s_-]?rip|lp[\s_-]?rip|33\s?rpm|45\s?rpm)(?![a-z])", t) and \
            not re.search(r"mini[\s_-]?lp|paper[\s_-]?sleeve", t):
        return "Vinyl"
    return "CD"


def catno_of(text):
    m = CAT_RX.search(text or "")
    return re.sub(r"\s+", " ", m.group(0)).upper() if m else None


# ---------------------------------------------------------------- crawl
TOR_Q = ["Japan CD FLAC", "Japanese pressing", "Japan press FLAC", "SHM-CD", "SHM-CD FLAC", "Blu-spec CD", "Blu-spec CD2", "UHQCD",
         "K2HD", "SHM-SACD", "Japan SACD", "Japan vinyl", "Japan LP OBI", "vinyl Japan press", "Japanese edition FLAC", "Japan 1st press",
         "mini LP CD Japan", "paper sleeve Japan", "Platinum SHM", "Japan remaster FLAC"]
TOR_RT = ["Japan", "SHM-CD", "Blu-spec", "UHQCD", "Japan LP", "Japan 1st press", "TOCP", "ESCA", "SRCS", "CSCS", "32XD", "35DP",
          "CP32", "SICP", "UICY", "WPCR", "VICP", "AMCY", "POCP", "MVCZ", "TOCJ", "UCCU", "Japan Rock", "Japan Jazz", "Japan Pop",
          "Japan Classical", "Japan Soul", "Japan Progressive", "Japan Blues"]
SLSK_Q = ["japan flac", "japan press flac", "japanese pressing", "shm-cd", "shm cd flac", "blu-spec", "uhqcd", "k2hd", "shm-sacd",
          "japan sacd", "japan vinyl", "japan lp", "obi vinyl", "jp press", "japan 1st press", "TOCP", "ESCA", "SRCS", "32XD",
          "35DP", "CP32", "SICP", "UICY", "WPCR", "VICP"]
SHELF_TTL = 12 * 3600
SHELF = {"t": 0, "building": False, "stage": "", "albums": [], "errors": []}
SH_LOCK = threading.Lock()
AUDIO_EVID = re.compile(r"(?i)\b(flac|wav|ape|alac|wv|wavpack|dsd\d*|dsf|dff|sacd|iso|lossless|(16|24|32)[ -]?bit|(16|24|32)\s?[/_-]\s?(44|48|88|96|176|192)|mp3|kbps)\b")
NOT_MUSIC = re.compile(r"(?i)\b(audiobook|m4b|unabridged|epub|pdf|x26[45]|h26[45]|1080p|720p|2160p|dvdrip|bdrip|web-?dl|anime|manga|ost\s+game|"
                       r"blu-?ray(?!\s?spec)|bdmv|dvd9|dvd5|psp|ps2|ps3|nds|switch|gamecube|wii)\b")


DISC_LEAF = re.compile(r"(?i)\s*(?:shm[\s_-]?(?:cd|sacd)|blu[\s_-]?spec(?:[\s_-]?cd\d?)?|uhq[\s_-]?cd|sacd|cd|disc|disk)\s*\d{1,2}(?:\s+\d)?\s*")


def _copy(c, text):
    c["jfmt"] = fmt_of(text)
    c["catno"] = catno_of(text)
    if not c.get("label"):
        c["label"] = c["catno"]
    return c


def _torrent_copies(q, trackers=None):
    try:
        res, _ = E.fan_out(q, [3000], trackers, deadline=35)
    except Exception as e:
        SHELF["errors"].append(f"{q}: {e}"[:160])
        return []
    out = []
    for r in res:
        t = r.get("Title") or ""
        if not is_japan(t) or r.get("TrackerId") in E.PRIVATE_IX or NOT_MUSIC.search(t):
            continue
        it = E.torrent_item(r)
        if it["cat"] not in ("music", "other"):
            continue
        if not (it.get("tracker") or "").lower().startswith("rutracker") and not AUDIO_EVID.search(t):
            continue
        c = _copy(reel.copy_from_torrent(it, r), t)
        c["speed"] = None
        if c.get("album"):
            out.append(c)
    return out


def _slsk_copies(q):
    try:
        resp = S.run_search(q, None, background=True)
    except Exception as e:
        SHELF["errors"].append(f"Soulseek {q}: {e}"[:160])
        return []
    out = []
    for g in E.slsk_groups(q, resp, "music"):
        if g["locked"] or g["files"] < 3 or not is_japan(g["dir"]) or NOT_MUSIC.search(g["dir"]):
            continue
        exts = {f["filename"].rpartition(".")[2].lower() for f in g.get("_files") or []}
        if not exts & S.LOSSLESS:
            continue
        parts = [x for x in g["dir"].split("\\") if x]
        if len(parts) > 1 and DISC_LEAF.fullmatch(parts[-1]):      # "...\\Hardwired (SHM-CD)\\SHM-CD 01" -> album folder is the parent
            g = dict(g, dir="\\".join(parts[:-1]))
        c = _copy(reel.copy_from_slsk(g), g["dir"] + " " + parts[-1])
        c["speed"] = None
        if c["album"]:
            out.append(c)
    return out


def group(copies):
    albums = [a for a in reel.group_albums(copies) if not DISC_LEAF.fullmatch(a["album"] or "")]
    for a in albums:
        a.pop("speeds", None)
        a["formats"] = sorted({c.get("jfmt") or "CD" for c in a["copies"]})
        a["catnos"] = sorted({c["catno"] for c in a["copies"] if c.get("catno")})[:4]
        a["sources"] = sorted({"RuTracker" if (c.get("where") or "").lower().startswith("rutracker") else
                               "Soulseek" if c["src"] == "slsk" else "Other trackers" for c in a["copies"]})
    return albums


def mark_library(albums):
    for a in albums:
        hit = None
        try:
            hit = E.in_library(f"{a['artist']} {a['album']}", a.get("year"), "music")
        except Exception:
            pass
        a["have"] = {"name": hit["name"]} if hit else None


def build_shelf():
    with SH_LOCK:
        if SHELF["building"]:
            return False
        SHELF["building"] = True
        SHELF["errors"] = []
    try:
        from concurrent.futures import ThreadPoolExecutor
        copies = []
        tsteps = [(q, None) for q in TOR_Q] + [(q, ["rutracker"]) for q in TOR_RT]
        done = [0]
        total = len(tsteps) + len(SLSK_Q)

        def one(st):
            r = _torrent_copies(*st)
            done[0] += 1
            SHELF["stage"] = f"torrent sites: {done[0]}/{len(tsteps)} searches done"
            return r
        with ThreadPoolExecutor(4) as ex:
            for r in ex.map(one, tsteps):
                copies += r
        for i, q in enumerate(SLSK_Q):
            SHELF["stage"] = f"Soulseek: “{q}” ({len(tsteps) + i + 1}/{total})"
            copies += _slsk_copies(q)
            time.sleep(2)
        albums = group(copies)
        mark_library(albums)
        with SH_LOCK:
            SHELF.update(t=time.time(), albums=albums, stage="")
        E._save("japan-shelf.json", {"t": SHELF["t"], "albums": albums})
        print(f"japan shelf: {len(albums)} albums from {len(copies)} copies", flush=True)
        return True
    finally:
        SHELF["building"] = False
        SHELF["stage"] = ""


def stats(albums):
    d = {}
    for a in albums:
        for f in a["formats"]:
            d[f] = d.get(f, 0) + 1
    return {"albums": len(albums), "copies": sum(len(a["copies"]) for a in albums),
            "have": sum(1 for a in albums if a.get("have")), "formats": sorted(d.items(), key=lambda kv: -kv[1])}


def shelf_view():
    albums = SHELF["albums"]
    if albums and not albums[0].get("_lib_t") == E._lib["t"]:
        mark_library(albums)
        for a in albums:
            a["_lib_t"] = E._lib["t"]
    view = []
    for a in albums:
        b = {k: v for k, v in a.items() if not k.startswith("_") and k != "copies"}
        b["copies"] = [{k: v for k, v in c.items() if not k.startswith("_")} for c in a["copies"]]
        view.append(b)
    return {"t": SHELF["t"], "building": SHELF["building"], "stage": SHELF["stage"], "errors": SHELF["errors"][-5:],
            "albums": view, "stats": stats(albums)}


def _load_shelf():
    d = E._load("japan-shelf.json", {})
    albums = d.get("albums") or []
    for a in albums:          # links live only in server memory: hand out fresh tokens for the saved ones
        for c in a["copies"]:
            if c["src"] == "torrent" and c.get("_link"):
                c["ref"] = "t:" + E.link_token(c["_link"])
    albums = [a for a in albums if not DISC_LEAF.fullmatch(a.get("album") or "")]
    SHELF.update(t=d.get("t", 0), albums=albums)


def shelf_loop():
    _load_shelf()
    time.sleep(300)               # after the reel/cassette crawls have started
    while True:
        try:
            if time.time() - SHELF["t"] > SHELF_TTL:
                build_shelf()
        except Exception as e:
            import traceback; traceback.print_exc()
            print("japan shelf crawl failed", e, flush=True)
        time.sleep(600)


def handle_get(sub, qs):
    if sub == "shelf":
        return 200, shelf_view()
    return 404, {"error": "not found"}


def handle_post(sub, body):
    if sub == "refresh":
        if SHELF["building"]:
            return 200, {"ok": True, "already": True}
        threading.Thread(target=build_shelf, daemon=True).start()
        return 200, {"ok": True}
    return 404, {"error": "not found"}


def bind(server_module, engine_module):
    global S, E
    S, E = server_module, engine_module
    threading.Thread(target=shelf_loop, daemon=True).start()
