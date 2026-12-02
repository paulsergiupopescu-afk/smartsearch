"""Universal search engine on top of Jackett + slskd + qBittorrent.

Bound to server.py at startup (engine.bind(server_module)) so it shares the slskd
client, the slskd search-start lock (HTTP 429 guard), the qBit session and the
torrent helpers with the album finder.

Endpoints (all under /api/x/, auth checked by server.py):
  GET  cats                 category tree + indexers
  POST search {q,cat,src}   start a unified search job -> {id}
  GET  job/<id>             job state + results
  GET  browse?cat=&sub=&tracker=&q=   latest/popular torrents in a category (cached)
  POST detail {ref}         file list (torrent) / full folder (soulseek) + "connections"
  GET  user?u=              a Soulseek user's shared folders (cached)
  GET  userdir?u=&d=        files of one shared folder
  POST grab {ref, files?}   send a torrent to qBit or queue a soulseek folder, routed by category
  GET  downloads            qBit + slskd transfers + organizer log
  POST dlaction {...}       pause/resume/remove torrent, prio_on/prio_off, cancel/clear soulseek transfers
  GET  history / POST history  shared recent searches (all your devices)
"""
import calendar, datetime, json, os, re, sys, threading, time, uuid, urllib.parse, urllib.request, urllib.error
from concurrent.futures import ThreadPoolExecutor
import music
import films
import dcpp
import ytsrc
import reel
import japan
import want as wantmod
import cass
import art
import wii
import ctl
import report
import shoplink

S = None            # server module, set by bind()
DATA = os.environ.get("DATA_DIR", "/data")
LIB = os.environ.get("LIBRARY_DIR", "/media")
ORG_LOG = os.environ.get("ORGANIZER_LOG", "/organizer/organizer.log")


def _flag(name):
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


# Where downloads go. Each category gets SAVE_ROOT/<Folder>, overridable per category with SAVE_<KEY>
# (e.g. SAVE_MUSIC=/data/music-inbox). These are paths as qBittorrent sees them.
SAVE_ROOT = os.environ.get("SAVE_ROOT", "/downloads").rstrip("/")
INCOMPLETE_DIR = os.environ.get("INCOMPLETE_DIR", "").rstrip("/")     # optional qBit "keep incomplete torrents in"
ORGANIZER = _flag("ORGANIZER")          # an external organizer watches DATA_DIR/sync-request (see README)
SPORTS_SORTER = _flag("SPORTS_SORTER")  # an external sorter watches DATA_DIR/sports-request
HOST_TOOLS = _flag("HOST_TOOLS")        # a host-side runner handles DATA_DIR/control requests (Tape Lab, library tools; see README)
PROTECTED_PATHS = tuple(x.strip().rstrip("/") for x in os.environ.get("PROTECTED_PATHS", "").split(",") if x.strip())
POOL = ThreadPoolExecutor(max_workers=10)
SUBPOOL = ThreadPoolExecutor(max_workers=8)      # sub-queries of a POOL task (a pool waiting on itself can deadlock)

VIDEO = {"mkv", "mp4", "avi", "m4v", "mov", "ts", "wmv", "mpg", "mpeg", "webm", "iso", "vob", "m2ts"}
AUDIO = {"mp3", "flac", "m4a", "ogg", "opus", "wav", "aiff", "aif", "ape", "wv", "alac", "aac", "wma", "dsf", "dff"}
ABOOK = {"m4b", "mp3", "m4a", "aac", "ogg", "opus", "flac", "aax"}
EBOOK = {"epub", "pdf", "mobi", "azw", "azw3", "djvu", "cbz", "cbr", "cb7", "fb2", "lit", "txt", "rtf", "doc", "docx", "chm"}
SOFT = {"exe", "msi", "iso", "dmg", "pkg", "zip", "rar", "7z", "apk", "ipa", "deb", "rpm", "appimage", "tar", "gz", "xz", "bin"}
GAME = {"iso", "zip", "rar", "7z", "nsp", "xci", "chd", "cso", "pkg", "rvz", "wbfs", "3ds", "nds", "gba", "sfc", "smc", "nes", "z64", "exe", "bin", "cue"}

# key: label, icon, torznab cats, sub-cats, soulseek extensions, qBit category -> save path, slsk route
CATS = {
    "movies": {"label": "Movies", "icon": "film", "tz": [2000],
               "subs": [("UHD / 4K", 2045), ("HD", 2040), ("SD", 2030), ("BluRay", 2050), ("WEB-DL", 2080), ("DVD", 2070), ("3D", 2060), ("Foreign", 2010)],
               "ext": VIDEO, "save": ""},
    "tv": {"label": "TV", "icon": "tv", "tz": [5000],
           "subs": [("UHD / 4K", 5045), ("HD", 5040), ("SD", 5030), ("Documentary", 5080), ("Foreign", 5020), ("WEB-DL", 5010)],
           "ext": VIDEO, "save": ""},
    "sports": {"label": "Sports", "icon": "sports", "tz": [5060], "subs": [],
               "leagues": ["NFL", "NCAA Football", "NBA", "NHL", "MLB", "Formula 1", "NASCAR", "UFC", "MotoGP", "Premier League", "Champions League"],
               "ext": VIDEO, "save": "", "direct": True},
    "anime": {"label": "Anime", "icon": "anime", "tz": [5070], "subs": [],
              "ext": VIDEO, "save": ""},
    "music": {"label": "Music", "icon": "music", "tz": [3000],
              "subs": [("Lossless", 3040), ("MP3", 3010), ("Music video", 3020), ("Other", 3050)],
              "ext": AUDIO, "save": ""},
    "audiobooks": {"label": "Audiobooks", "icon": "headphones", "tz": [3030], "subs": [],
                   "ext": ABOOK, "save": ""},
    "books": {"label": "Books", "icon": "book", "tz": [7000],
              "subs": [("E-books", 7020), ("Comics", 7030), ("Magazines", 7010), ("Technical", 7040), ("Foreign", 7060), ("Other", 7050)],
              "ext": EBOOK, "save": ""},
    "games": {"label": "Games", "icon": "game", "tz": [4050, 1000],
              "subs": [("PC", 4050), ("PS4", 1180), ("PS3", 1080), ("Xbox One", 1140), ("Xbox 360", 1050), ("Switch / Wii U", 1130), ("Wii", 1030), ("3DS", 1110), ("Other consoles", 1090)],
              "ext": GAME, "save": ""},
    "software": {"label": "Software", "icon": "app", "tz": [4000],
                 "subs": [("Windows", 4010), ("Disc images", 4020), ("Mac", 4030), ("iOS", 4060), ("Android", 4070), ("Other", 4040)],
                 "ext": SOFT, "save": ""},
    "other": {"label": "Other", "icon": "box", "tz": [8000], "subs": [],
              "ext": None, "save": ""},
}
_FOLDER = {"movies": "Movies", "tv": "TV", "sports": "Sports", "anime": "Anime", "music": "Music", "audiobooks": "Audiobooks",
           "books": "Books", "games": "Games", "software": "Software", "other": "Other"}
for _k, _c in CATS.items():
    _c["save"] = os.environ.get("SAVE_" + _k.upper()) or f"{SAVE_ROOT}/{_FOLDER.get(_k, _k.title())}"
    _c["dest"] = os.environ.get("DEST_" + _k.upper()) or _c["save"]     # label shown in the UI
ALL_TZ = [2000, 5000, 3000, 7000, 4000, 1000, 8000]
# Jackett indexer ids that are never queried in normal fan-outs (e.g. private trackers with strict rules).
PRIVATE_IX = {x.strip() for x in os.environ.get("PRIVATE_INDEXERS", "").split(",") if x.strip()}


def cat_of_tz(cid):
    """Torznab category id -> our category key."""
    try:
        cid = int(cid)
    except (TypeError, ValueError):
        return "other"
    if cid == 3030:
        return "audiobooks"
    if cid == 5070:
        return "anime"
    if cid == 5060:
        return "sports"
    if cid == 4050 or 1000 <= cid < 2000:
        return "games"
    top = cid // 1000 * 1000 if cid < 100000 else None
    return {2000: "movies", 5000: "tv", 3000: "music", 7000: "books", 4000: "software", 8000: "other"}.get(top, "other")


SPORT_RX = re.compile(
    r"\b(nfl|nba|wnba|nhl|mlb|mls|ncaaf|ncaab|ncaa|ufc|nascar|indy ?car|moto ?gp|super ?bowl|stanley ?cup|world ?series|"
    r"march ?madness|college ?(football|basketball)|premier ?league|epl|champions ?league|ucl|europa ?league|la ?liga|"
    r"serie ?a|bundesliga|ligue ?1|liga ?1|superliga|wwe|formula ?(1|one))\b"
    r"|\bf1\b(?=.*\b(gp|race|qualifying|sprint|practice|round|20\d\d \d\d)\b)"
    r"|\bgrand ?prix\b(?=.*\b(race|qualifying|sprint|practice|20\d\d)\b)|\b20\d\d\b.*\bgrand ?prix\b"
    r"|\bboxing\b(?=.*\b(vs?|fight|ppv|card|title|championship)\b)", re.I)
MATCHUP_RX = re.compile(r"(?<![A-Za-z])[A-Za-z]{2,4} ?@ ?[A-Za-z]{2,4}(?![A-Za-z])")
ABOOK_RX = re.compile(r"\b(audio ?books?|unabridged|abridged|narrated|read by|audible|m4b|aax|dramati[sz]ed|full cast|radio drama)\b", re.I)
TV_RX = re.compile(r"\bS\d{1,2} ?E\d{1,3}\b|\bseason \d+|\bcomplete series\b", re.I)
NONVIDEO_CATS = {"music", "books", "audiobooks", "games", "software"}


def detect_route(title, cat, exts=()):
    """Which pipeline a download should go through (the user can still pick another one in the UI)."""
    t = re.sub(r"[._]+", " ", title or "")
    exts = set(exts or ())
    cat = cat if cat in CATS else "other"
    videoish = cat not in NONVIDEO_CATS or bool(exts & (VIDEO - {"iso", "bin"}))
    if videoish and (SPORT_RX.search(t) or MATCHUP_RX.search(title or "")):
        return "sports"
    if cat in ("books", "music", "audiobooks", "other") and (exts & {"m4b", "aax"} or ABOOK_RX.search(t)):
        return "audiobooks"
    if cat == "movies" and TV_RX.search(t):
        return "tv"
    return cat


QBIT_ROUTE = {"Sports": "sports", "music": "music", "nfl": "sports", "nba": "sports", "nhl": "sports", "mlb": "sports",
              "f1": "sports", "ufc": "sports", "nascar": "sports", "ncaa-football": "sports", "premier-league": "sports"}
STAGING = tuple({c["save"] for c in CATS.values()} | ({INCOMPLETE_DIR} if INCOMPLETE_DIR else set()))


SPORT_LEAGUES = [("NFL", r"\bnfl\b|super ?bowl", "football/nfl"),
                 ("NCAA Football", r"\bncaaf\b|ncaa ?football|college ?football|\bcfb\b", "football/college-football"),
                 ("NCAA Basketball", r"\bncaab\b|ncaa ?basketball|college ?basketball|march ?madness", "basketball/mens-college-basketball"),
                 ("WNBA", r"\bwnba\b", "basketball/wnba"), ("NBA", r"\bnba\b", "basketball/nba"),
                 ("NHL", r"\bnhl\b|stanley ?cup", "hockey/nhl"), ("MLB", r"\bmlb\b|world ?series", "baseball/mlb")]
_MON = {m: i + 1 for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split())}


def _labor_day(y):
    d = datetime.date(y, 9, 1)
    return d + datetime.timedelta(days=(7 - d.weekday()) % 7)


def sport_info(title):
    """League / week / date of a sports release name, for the Game finder filters (names only, never results)."""
    t = re.sub(r"[_]+", " ", title or "")
    flat = re.sub(r"(?<=[A-Za-z])\.(?=[A-Za-z])", " ", t)
    league = next((n for n, rx, _ in SPORT_LEAGUES if re.search(rx, flat, re.I)), None)
    d = None
    for rx, order in ((r"(?<!\d)(20\d\d)[-./ ](\d{1,2})[-./ ](\d{1,2})(?!\d)", "ymd"), (r"(?<!\d)(\d{1,2})[-./](\d{1,2})[-./](20\d\d)(?!\d)", "dmy")):
        m = re.search(rx, flat)
        if m:
            a, b, c = (int(x) for x in m.groups())
            y, mo, dd = (a, b, c) if order == "ymd" else (c, b, a)
            if order == "dmy" and mo > 12 >= dd:
                mo, dd = dd, mo
            try:
                d = datetime.date(y, mo, dd)
                break
            except ValueError:
                pass
    if not d:
        m = re.search(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.? (\d{1,2})(?:st|nd|rd|th)?,? (20\d\d)\b", flat, re.I) \
            or re.search(r"\b(\d{1,2})(?:st|nd|rd|th)? (jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]* (20\d\d)\b", flat, re.I)
        if m:
            g = m.groups()
            mon, day = (g[0], g[1]) if g[0][0].isalpha() else (g[1], g[0])
            try:
                d = datetime.date(int(g[2]), _MON[mon[:3].lower()], int(day))
            except ValueError:
                pass
    m = re.search(r"\b(?:week|wk|w)[ .-]?(\d{1,2})\b", flat, re.I)
    week = int(m.group(1)) if m else None
    if week is None and d and league in ("NFL", "NCAA Football"):
        y = d.year if d.month >= 3 else d.year - 1
        start = _labor_day(y) + datetime.timedelta(days=1 if league == "NFL" else -6)
        week = max(1, (d - start).days // 7 + 1)
    return {"league": league, "week": week, "date": d.isoformat() if d else None}


_TEAMS_CACHE = {}


def sport_teams(league):
    path = next((p for n, _, p in SPORT_LEAGUES if n == league), None)
    if not path:
        return []
    hit = _TEAMS_CACHE.get(path)
    if hit and time.time() - hit[0] < 86400:
        return hit[1]
    req = urllib.request.Request(f"https://site.api.espn.com/apis/site/v2/sports/{path}/teams?limit=1000", headers={"User-Agent": "Mozilla/5.0"})
    raw = json.loads(urllib.request.urlopen(req, timeout=20).read())
    out = []
    for x in raw["sports"][0]["leagues"][0]["teams"]:
        x = x["team"]
        out.append({"abbr": x.get("abbreviation", ""), "name": x.get("name", ""), "location": x.get("location", ""),
                    "display": x.get("displayName", ""), "short": x.get("shortDisplayName", ""),
                    "logo": next((l["href"] for l in x.get("logos", []) if "default" in l.get("rel", [])), (x.get("logos") or [{}])[0].get("href", ""))})
    out.sort(key=lambda t: t["display"])
    _TEAMS_CACHE[path] = (time.time(), out)
    return out


FINDER_TOKEN = {"NFL": "NFL", "NCAA Football": "NCAAF", "NCAA Basketball": "NCAAB", "NBA": "NBA", "NHL": "NHL", "MLB": "MLB", "WNBA": "WNBA"}


def finder_team(f):
    tm = (f.get("tm") or "").strip()
    if not tm:
        return None
    try:
        ts = sport_teams(f["lg"])
    except Exception:
        ts = []
    low = tm.lower()
    t = next((t for t in ts if low in (t["display"].lower(), t["name"].lower(), t["abbr"].lower(), t["location"].lower(), t["short"].lower())), None)
    keys = {low}
    if t:
        keys |= {k.lower() for k in (t["abbr"], t["name"], t["short"]) if k and len(k) >= 2}
        if f["lg"].startswith("NCAA") and t["location"]:
            keys.add(t["location"].lower())
    return t, keys


def finder_queries(f):
    L = FINDER_TOKEN.get(f["lg"], f["lg"])
    qs = [L]
    tt = finder_team(f)
    if tt:
        t = tt[0]
        if t:
            qs += [f"{L} {t['location'] if f['lg'].startswith('NCAA') else t['name']}", f"{L} {t['abbr']}"]
        else:
            qs.append(f"{L} {f['tm']}")
    if f.get("dt"):
        d = datetime.date.fromisoformat(f["dt"])
        qs += [f"{L} {d:%Y.%m.%d}", f"{L} {d:%d.%m.%Y}"]
    if f.get("wk"):
        qs += [f"{L} week {int(f['wk'])}", f"{L} W{int(f['wk']):02d}"]
    out = []
    for x in qs:
        if x not in out:
            out.append(x)
    return out[:7]


def finder_filter(items, f):
    tt = finder_team(f)
    want_d = datetime.date.fromisoformat(f["dt"]) if f.get("dt") else None
    wk = int(f["wk"]) if f.get("wk") else None
    out = []
    for it in items:
        if it.get("route") != "sports":
            continue
        si = it.get("sport") or sport_info(it.get("title"))
        if si.get("league") and si["league"] != f["lg"]:
            continue
        if wk and si.get("week") != wk:
            continue
        if want_d and (not si.get("date") or abs((datetime.date.fromisoformat(si["date"]) - want_d).days) > 1):
            continue
        if tt:
            low = re.sub(r"[._]+", " ", (it.get("title") or "") + " " + (it.get("path") or "")).lower()
            if not any(re.search(r"(?<![a-z])" + re.escape(k) + r"(?![a-z])", low) for k in tt[1]):
                continue
        out.append(it)
    bits = [f["lg"]] + ([f"week {wk}"] if wk else []) + ([f"{want_d:%b} {want_d.day}, {want_d.year}"] if want_d else []) + ([f["tm"]] if tt else [])
    return out, f"Game finder: {len(out)} of {len(items)} results match " + " · ".join(bits)


def torrent_route(t):
    c = t.get("category") or ""
    if c.startswith("ss-") and c[3:] in CATS:
        base = c[3:]
    else:
        base = QBIT_ROUTE.get(c, "other")
    return detect_route(t.get("name"), base)


def guess_cat_from_files(exts):
    """Soulseek results carry no category: guess one from the file extensions."""
    if not exts:
        return "other"
    if "m4b" in exts or "aax" in exts:
        return "audiobooks"
    if exts & VIDEO - {"iso", "bin"}:
        return "movies"
    if exts & AUDIO:
        return "music"
    if exts & EBOOK:
        return "books"
    if exts & {"nsp", "xci", "chd", "cso", "rvz", "wbfs", "3ds", "nds", "gba", "sfc", "smc", "nes", "z64"}:
        return "games"
    if exts & SOFT:
        return "software"
    return "other"


# ---------------------------------------------------------------- release-name parsing
RX = [  # (group, label, regex, tone)  tone: q=quality, g=good, w=warning
    ("res", "2160p", r"\b(2160p|4k|uhd)\b", "q"), ("res", "1080p", r"\b1080[pi]\b", "q"),
    ("res", "720p", r"\b720p\b", ""), ("res", "480p", r"\b(480p|576p|sd)\b", ""),
    ("src", "VHS", r"\b(vhs-?rip|vhs|s-?vhs|vhs-?c|betamax|vcr ?rip)\b", "g"), ("src", "LaserDisc", r"\b(laser ?disc|ld-?rip)\b", "g"),
    ("src", "Remux", r"\bremux\b", "g"), ("src", "BluRay", r"\b(blu-?ray|bdrip|brrip|bd25|bd50|bdremux)\b", "g"),
    ("src", "WEB-DL", r"\bweb-?dl\b", ""), ("src", "WEBRip", r"\bweb-?rip\b|\bweb\b", ""),
    ("src", "HDTV", r"\bhdtv\b", ""), ("src", "DVD", r"\b(dvdrip|dvd5|dvd9|dvd)\b", ""),
    ("src", "HDRip", r"\bhdrip\b", ""), ("src", "CAM", r"\b(cam|camrip|hdcam|telesync|hdts|ts|tc)\b", "w"),
    ("codec", "HEVC", r"\b(x265|hevc|h\.?265)\b", ""), ("codec", "H.264", r"\b(x264|h\.?264|avc)\b", ""),
    ("codec", "AV1", r"\bav1\b", ""),
    ("hdr", "DV", r"\b(dv|dovi|dolby ?vision)\b", "q"), ("hdr", "HDR", r"\bhdr(10\+?)?\b", "q"),
    ("aud", "Atmos", r"\batmos\b", "q"), ("aud", "TrueHD", r"\btruehd\b", ""), ("aud", "DTS", r"\bdts(-?hd|-?x)?\b", ""),
    ("aud", "5.1", r"\b(5\.1|ddp?5\.1|ac3)\b", ""),
    ("mus", "Hi-Res", r"\b(24[ -]?bit|24[-/]\d{2,3}|hi-?res|dsd|sacd)\b", "q"), ("mus", "FLAC", r"\b(flac|lossless|alac|ape)\b", "g"),
    ("mus", "MP3 320", r"\b320\b", ""), ("mus", "MP3", r"\bmp3\b", ""), ("mus", "Vinyl", r"\b(vinyl|lp|needle ?drop)\b", ""),
    ("mus", "Reel-to-reel", r"reel[\s_-]*to[\s_-]*reel|(?<![a-z0-9])r2r(?![a-z0-9])|\d\s?[½¾]?\s?ips\b|[½¾]\s?ips\b|tape[\s_-]?project|\bquad[\s_-]?reel|[\[(]\s*reel\s*[\])]", "q"),
    ("mus", "Cassette", r"\b(cassette|tape ?rip|\[mc\])\b", ""), ("mus", "Discography", r"\b(discography|discografia|дискография)\b", "q"),
    ("book", "EPUB", r"\bepub\b", "g"), ("book", "PDF", r"\bpdf\b", ""), ("book", "MOBI", r"\b(mobi|azw3?)\b", ""),
    ("book", "Comic", r"\b(cbr|cbz)\b", ""), ("book", "M4B", r"\bm4b\b", "g"), ("book", "Unabridged", r"\bunabridged\b", "g"),
    ("book", "Abridged", r"\babridged\b", "w"),
    ("sw", "Portable", r"\bportable\b", ""), ("sw", "Repack", r"\brepack\b", ""), ("sw", "x64", r"\b(x64|64-?bit)\b", ""),
    ("sw", "macOS", r"\b(macos|mac os|osx)\b", ""), ("sw", "GOG", r"\bgog\b", "g"), ("sw", "FitGirl", r"\bfitgirl\b", ""),
]
RX_C = [(g, l, re.compile(r, re.I), t) for g, l, r, t in RX]
EP_RX = re.compile(r"\bS(\d{1,2})[ ._-]?E(\d{1,3})(?:[-E]+(\d{1,3}))?\b|\b(\d{1,2})x(\d{2})\b", re.I)
SEASON_RX = re.compile(r"\b(?:S(\d{1,2})(?!\d|[ ._-]?E\d)|season[ ._-]?(\d{1,2})|сезон[ ._-]?(\d{1,2}))\b", re.I)
YEAR_RX = re.compile(r"(?<![\d])((?:19[2-9]|20[0-4])\d)(?![\d])")
CUT_RX = re.compile(r"\b(2160p|1080[pi]|720p|480p|4k|uhd|bluray|blu-ray|bdrip|brrip|web-?dl|web-?rip|webrip|hdtv|dvdrip|hdrip|remux|"
                    r"x26[45]|h\.?26[45]|hevc|complete|proper|repack|extended|unrated|imax|multi|dual|flac|mp3|320|epub|pdf|mobi)\b", re.I)


def parse_release(title):
    t = title or ""
    flat = re.sub(r"[._]+", " ", t)
    tags, seen = [], set()
    for g, l, rx, tone in RX_C:
        if g in ("res", "src", "codec") and g in seen:
            continue
        if rx.search(flat):
            if l == "CAM" and not re.search(r"\b(cam|camrip|hdcam|telesync|hdts)\b", flat, re.I) and not re.search(r"\bts\b", flat):
                continue
            seen.add(g)
            tags.append({"t": l, "c": tone})
    # 2026-11-29: Dolby-Vision-only releases (DV, no HDR10 base layer = profile 5) do not play on many TVs: flag them, rank them last
    if re.search(r"\b(dv|dovi|dolby vision)\b", flat, re.I) and not re.search(r"\bhdr(10)?\+?\b", flat, re.I):
        tags.append({"t": "DV only — no HDR10, may not play", "c": "bad"})
    info = {"tags": tags}
    m = EP_RX.search(flat)
    if m:
        s = int(m.group(1) or m.group(4)); e = int(m.group(2) or m.group(5))
        info["season"], info["episode"] = s, e
        tags.insert(0, {"t": f"S{s:02d}E{e:02d}", "c": "q"})
    else:
        m2 = SEASON_RX.search(flat)
        if m2:
            info["season"] = int(next(x for x in m2.groups() if x))
            tags.insert(0, {"t": f"Season {info['season']}", "c": "q"})
    years = YEAR_RX.findall(flat)
    if years:
        info["year"] = int(years[0])
    # clean title: text before the first year / episode / quality token
    cut = len(flat)
    for rx in (EP_RX, SEASON_RX, CUT_RX):
        mm = rx.search(flat)
        if mm and mm.start() > 0:
            cut = min(cut, mm.start())
    ym = YEAR_RX.search(flat)
    if ym and ym.start() > 2:
        cut = min(cut, ym.start())
    ct = re.sub(r"^\s*(\[[^\]]*\]\s*)+", "", flat[:cut])      # leading [group] tags
    ct = re.sub(r"[\[\(\{][^\]\)\}]*$", "", ct)               # dangling brackets
    ct = re.sub(r"\s+", " ", ct).strip(" -–—[](){}/|,:")
    info["clean"] = ct or flat.strip()[:80]
    return info


def human(n):
    n = float(n or 0)
    for u in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or u == "TB":
            return f"{n:.0f} {u}" if u in ("B", "KB") else f"{n:.1f} {u}"
        n /= 1024


# ---------------------------------------------------------------- relevance
CYR = {"а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "zh", "з": "z", "и": "i", "й": "i", "к": "k",
       "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f", "х": "kh", "ц": "ts",
       "ч": "ch", "ш": "sh", "щ": "shch", "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
       "і": "i", "ї": "i", "є": "e", "ґ": "g", "ў": "u"}
HAS_CYR = re.compile(r"[Ѐ-ӿ]")


def translit(s):
    """Cyrillic -> Latin, so "Сталкер" and "Stalker" can match (norm() would otherwise drop Cyrillic entirely)."""
    s = s or ""
    return "".join(CYR.get(c, c) for c in s.lower()) if HAS_CYR.search(s) else s


def tokens(s):
    return [w for w in S.norm(translit(s)).split() if w]


def relevance(q, text):
    """Share of query words found in text (prefix/fuzzy tolerant), 0..1."""
    qw = [w for w in tokens(q) if w not in S.STOP] or tokens(q)
    if not qw:
        return 1.0
    tw = tokens(text)
    tws = set(tw)
    hit = 0.0
    for w in qw:
        if w in tws:
            hit += 1
        elif len(w) >= 4 and any(x.startswith(w) or (len(x) >= 4 and w.startswith(x)) for x in tw):
            hit += 0.8
        elif len(w) >= 5 and any(S.ratio(w, x) >= 0.84 for x in tw if abs(len(x) - len(w)) <= 2):
            hit += 0.7
    r = hit / len(qw)
    joined = " ".join(tw)
    if " ".join(qw) in joined:
        r += 0.1          # phrase bonus
    return min(r, 1.1)


# ---------------------------------------------------------------- library index ("already have it")
_lib = {"t": 0, "items": [], "lock": threading.Lock()}
# "already in your library" check: folders under LIBRARY_DIR (missing ones are skipped). (folder, kind, depth)
LIB_ROOTS = [("Movies", "movies", 1), ("Videos", "movies", 1), ("TV", "tv", 1), ("music", "music", 1), ("Music", "music", 2),
             ("audiobooks", "audiobooks", 1), ("Audiobooks", "audiobooks", 1), ("books", "books", 2), ("Books", "books", 2)]


LIB_NOISE = {"book", "books", "by", "unabridged", "abridged", "dramatized", "dramatised", "audiobook", "audiobooks", "full", "cast",
             "flac", "mp3", "web", "cd", "vinyl", "cassette", "lp", "remastered", "deluxe", "edition", "complete", "collection",
             "series", "saga", "vol", "volume", "part", "the", "a", "an", "of", "and", "us", "uk", "eu", "jp", "bbc", "radio"}


def core_words(name):
    """Distinctive words of a title: no bracketed tags, years, stop/noise words."""
    name = re.sub(r"[\[\{][^\]\}]*[\]\}]|\((?:19|20)\d\d\)", " ", name or "")
    return {w for w in S.norm(name).split() if w not in LIB_NOISE and w not in S.STOP and not re.fullmatch(r"(19|20)\d\d", w)}


def library():
    with _lib["lock"]:
        if time.time() - _lib["t"] < 600:
            return _lib["items"]
        items = []

        def add(kind, name, path):
            y = YEAR_RX.search(name)
            items.append({"kind": kind, "name": name, "path": path, "n": S.norm(name), "w": core_words(name),
                          "y": int(y.group(1)) if y else None})
        for sub, kind, depth in LIB_ROOTS:
            root = os.path.join(LIB, sub)
            try:
                for e in os.scandir(root):
                    if e.name.startswith("."):
                        continue
                    name = os.path.splitext(e.name)[0] if e.is_file() else e.name
                    add(kind, name, f"{sub}/{e.name}")
                    if depth > 1 and e.is_dir():
                        for e2 in os.scandir(e.path):
                            if not e2.name.startswith("."):
                                add(kind, f"{e.name} - {os.path.splitext(e2.name)[0]}", f"{sub}/{e.name}/{e2.name}")
            except OSError:
                continue
        _lib["items"], _lib["t"] = items, time.time()
        return items


_inlib = {}


def in_library(clean, year=None, cat=None):
    library()                       # refreshes every 10 min; the memo below is per refresh
    key = (clean, year, cat)
    hit = _inlib.get(key)
    if hit and hit[0] == _lib["t"]:
        return hit[1]
    res = _in_library(clean, year, cat)
    if len(_inlib) > 20000:
        _inlib.clear()
    _inlib[key] = (_lib["t"], res)
    return res


def _in_library(clean, year=None, cat=None):
    A = core_words(clean)
    if not A:
        return None
    want_kind = {"anime": "tv"}.get(cat, cat)
    best = None
    for it in library():
        if cat and cat not in ("all", "other") and it["kind"] != want_kind:
            continue
        B = it["w"]
        if not B:
            continue
        inter = len(A & B)
        if inter < min(2, len(A), len(B)) or inter < 0.8 * min(len(A), len(B)) or inter < 0.5 * max(len(A), len(B)):
            continue
        if year and it["y"] and abs(year - it["y"]) > 1:
            continue        # same words, different year: a remake / another album
        q = inter / max(len(A), len(B))
        if best is None or q > best[0]:
            best = (q, it)
    return best[1] if best else None


# ---------------------------------------------------------------- persistence
def _load(name, default):
    try:
        with open(os.path.join(DATA, name)) as f:
            return json.load(f)
    except Exception:
        return default


_save_lock = threading.Lock()


def _save(name, val):
    with _save_lock:
        try:
            os.makedirs(DATA, exist_ok=True)
            tmp = os.path.join(DATA, name + ".tmp")
            with open(tmp, "w") as f:
                json.dump(val, f)
            os.replace(tmp, os.path.join(DATA, name))
        except OSError as e:
            print("save failed", name, e, flush=True)


_rmw_lock = threading.Lock()


def remember_intent(folder, cat, title):
    """Tell the organizer where a Soulseek folder belongs (it can't tell an audiobook from an album)."""
    with _rmw_lock:
        _remember_intent(folder, cat, title)


def _remember_intent(folder, cat, title):
    d = _load("intents.json", {})
    d[folder] = {"cat": cat, "title": title, "t": int(time.time())}
    cutoff = time.time() - 30 * 86400
    d = {k: v for k, v in d.items() if v.get("t", 0) > cutoff}
    _save("intents.json", d)


def add_history(q, cat):
    with _rmw_lock:
        _add_history(q, cat)


def _add_history(q, cat):
    h = [x for x in _load("history.json", []) if not (x["q"] == q and x["cat"] == cat)]
    h.insert(0, {"q": q, "cat": cat, "t": int(time.time())})
    _save("history.json", h[:30])


# ---------------------------------------------------------------- Jackett
_cache = {}


def jackett(query, tz, trackers=None, timeout=90, indexer="all"):
    params = [("apikey", S.JACKETT_KEY), ("Query", query or "")]
    params += [("Category[]", str(c)) for c in tz]
    params += [("Tracker[]", t) for t in (trackers or [])]
    url = f"{S.JACKETT}/api/v2.0/indexers/{urllib.parse.quote(indexer)}/results?" + urllib.parse.urlencode(params)
    return S.http_json(url, timeout=timeout) or {}


_indexers = {"t": 0, "list": []}
IX_LOCK = threading.Lock()


def note_indexers(d, partial=False):
    lst = [{"id": i.get("ID"), "name": i.get("Name"), "ok": i.get("Status") == 2, "n": i.get("Results", 0),
            "error": (i.get("Error") or "").split("\n")[0][:200]} for i in d.get("Indexers", [])]
    if not lst:
        return
    with IX_LOCK:
        if partial:     # one indexer's answer: update just that row
            cur = {x["id"]: x for x in _indexers["list"]}
            for x in lst:
                cur[x["id"]] = x
            lst = sorted(cur.values(), key=lambda x: (x["name"] or "").lower())
        _indexers.update(t=time.time(), list=lst)


_ix_fail = {}       # indexer id -> (consecutive failures, skip-until)


def fan_out(query, tz, trackers=None, deadline=35, on_part=None):
    """Ask every indexer separately in parallel; return what arrived by the deadline.
    One slow or broken site can't hold the whole search hostage like Jackett's 'all' endpoint does."""
    ids = [x["id"] for x in _indexers["list"] if x["id"]]
    if trackers:
        ids = [i for i in ids if i in trackers] or list(trackers)
    else:       # a site that just failed twice in a row gets a 10-minute break
        ids = [i for i in ids if _ix_fail.get(i, (0, 0))[1] < time.time() and i not in PRIVATE_IX]
    if not ids:
        try:
            d = jackett(query, tz, trackers, timeout=deadline + 30)
        except Exception as e:
            if on_part:
                on_part([], None)
            return [], {"all": {"error": f"Jackett: {e}"[:160], "s": deadline}}
        note_indexers(d)
        res = [r for r in d.get("Results", []) if trackers or r.get("TrackerId") not in PRIVATE_IX]
        if on_part:
            on_part(res, None)
        return res, {}
    results, status = [], {}
    lock = threading.Lock()

    def one(ix):
        t0 = time.time()
        try:
            d = jackett(query, tz, None, timeout=deadline, indexer=ix)
            res = d.get("Results", [])
            note_indexers(d, partial=True)
            with lock:
                results.extend(res)
                status[ix] = {"n": len(res), "s": round(time.time() - t0, 1)}
            _ix_fail.pop(ix, None)
            if on_part:
                on_part(res, ix)
        except Exception as e:
            with lock:
                status[ix] = {"error": str(e)[:120], "s": round(time.time() - t0, 1)}
            n = _ix_fail.get(ix, (0, 0))[0] + 1
            _ix_fail[ix] = (n, time.time() + 600 if n >= 2 else 0)
            if on_part:
                on_part([], ix)

    ths = [threading.Thread(target=one, args=(i,), daemon=True) for i in ids]
    for t in ths:
        t.start()
    end = time.time() + deadline + 2
    for t in ths:
        t.join(max(0.1, end - time.time()))
    with lock:
        for i in ids:
            status.setdefault(i, {"error": "too slow, skipped", "s": deadline})
        return list(results), dict(status)


def jackett_cached(query, tz, trackers=None, ttl=900):
    key = json.dumps([query, tz, trackers])
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    res, status = fan_out(query, tz, trackers, deadline=30)
    d = {"Results": res, "status": status}
    if len(_cache) > 200:
        _cache.clear()
    _cache[key] = (time.time(), d)
    return d


LINKS = {}           # token -> {"link": ..., "t": ...}; links carry the Jackett API key, keep them server-side
LINK_LOCK = threading.Lock()


def link_token(link):
    tok = uuid.uuid5(uuid.NAMESPACE_URL, link).hex[:16]
    with LINK_LOCK:
        LINKS[tok] = {"link": link, "t": time.time()}
        if len(LINKS) > 20000:
            for k in sorted(LINKS, key=lambda k: LINKS[k]["t"])[:5000]:
                LINKS.pop(k, None)
    return tok


def torrent_item(r, q=None):
    title = r.get("Title") or ""
    info = parse_release(title)
    cats = r.get("Category") or []
    cid = next((c for c in cats if c < 100000), cats[0] if cats else 8000)
    link = r.get("MagnetUri") or r.get("Link")
    item = {
        "src": "torrent", "title": title, "clean": info["clean"], "year": info.get("year"),
        "season": info.get("season"), "episode": info.get("episode"),
        "tags": info["tags"], "size": r.get("Size") or 0, "files": r.get("Files"),
        "seeders": r.get("Seeders") or 0, "peers": r.get("Peers") or 0, "grabs": r.get("Grabs"),
        "date": r.get("PublishDate"), "tracker": r.get("Tracker"), "trackerId": r.get("TrackerId"),
        "catdesc": r.get("CategoryDesc"), "cat": cat_of_tz(cid), "tz": cid,
        "details": r.get("Details") if (r.get("Details") or "").startswith("http") else None,
        "poster": r.get("Poster"), "imdb": r.get("Imdb"), "hash": (r.get("InfoHash") or "").lower() or None,
        "magnet": bool(r.get("MagnetUri")) and not r.get("Link"),
        "ref": "t:" + link_token(link) if link else None,
        "flink": "t:" + link_token(r["Link"]) if r.get("Link") else None,
    }
    item["route"] = detect_route(title, item["cat"])
    if item["route"] == "sports":
        item["sport"] = sport_info(title)
    if q is not None:
        item["rel"] = relevance(q, title)
    return item


def dedupe_torrents(items):
    out, seen = [], {}
    for it in items:
        if len(re.sub(r"[\[\(\{][^\]\)\}]*[\]\)\}]|[^A-Za-z0-9\u00C0-\uFFFF]|kbps|mp3|flac", "", it["title"], flags=re.I)) < 3:
            continue    # e.g. RuTracker titles after Jackett strips the Cyrillic: "[ 2023, 192 kbps, MP3]"
        k = it["hash"] or (S.norm(it["title"]), round((it["size"] or 0) / 1e6))
        if k in seen:
            o = seen[k]
            o["mirrors"] = o.get("mirrors", 0) + 1
            o.setdefault("trackers", [o["tracker"]])
            if it["tracker"] not in o["trackers"]:
                o["trackers"].append(it["tracker"])
            if it["seeders"] > o["seeders"]:      # keep the healthiest copy as the main one
                for f in ("seeders", "peers", "ref", "flink", "tracker", "details", "magnet", "trackerId"):
                    o[f] = it[f]
            continue
        seen[k] = it
        out.append(it)
    return out


# ---------------------------------------------------------------- Soulseek
def ext_of(fn):
    return fn.rsplit(".", 1)[-1].lower() if "." in fn[-8:] else ""


def slsk_groups(q, responses, cat):
    allow = CATS.get(cat, {}).get("ext") if cat != "all" else None
    groups = {}
    for r in responses:
        user = r.get("username")
        for f in (r.get("files") or []) + (r.get("lockedFiles") or []):
            fn = f.get("filename") or ""
            e = ext_of(fn)
            if allow is not None and e not in allow:
                continue
            if e in ("jpg", "jpeg", "png", "nfo", "txt", "log", "cue", "m3u", "sfv", "md5", "db", "ini", "url") and allow is None:
                continue
            d, _, base = fn.rpartition("\\")
            g = groups.get((user, d))
            if not g:
                g = groups[(user, d)] = {"user": user, "dir": d, "files": [], "exts": set(), "size": 0,
                                         "slot": r.get("hasFreeUploadSlot"), "speed": r.get("uploadSpeed") or 0,
                                         "queue": r.get("queueLength") or 0, "locked": False}
            g["files"].append({"filename": fn, "size": f.get("size") or 0, "bitRate": f.get("bitRate"),
                               "length": f.get("length"), "sampleRate": f.get("sampleRate"), "bitDepth": f.get("bitDepth")})
            g["exts"].add(e)
            g["size"] += f.get("size") or 0
            if f in (r.get("lockedFiles") or []):
                g["locked"] = True
    out = []
    for g in groups.values():
        parts = [p for p in g["dir"].split("\\") if p]
        folder = parts[-1] if parts else g["dir"]
        single = len(g["files"]) == 1
        base = g["files"][0]["filename"].rpartition("\\")[2] if single else folder
        if not single and re.fullmatch(r"(?i)(cd|disc|disk|side)\s*\d+|[\d\W]{1,4}|flac|mp3|\d{3,4}p?", folder or "") and len(parts) > 1:
            base = f"{parts[-2]} / {folder}"
        title = base if single else (f"{parts[-2]} / {folder}" if len(parts) > 1 and len(folder) < 18 and parts[-2].lower() not in ("music", "share", "downloads") else folder)
        exts = g["exts"]
        gcat = cat if cat != "all" else guess_cat_from_files(exts)
        text = g["dir"] + " " + (base if single else "")
        info = parse_release(title if single else folder)
        tags = list(info["tags"])
        fmt = sorted(exts, key=lambda x: -sum(1 for f in g["files"] if ext_of(f["filename"]) == x))[:3]
        for e in fmt:
            if e and not any(t["t"].lower() == e for t in tags):
                tags.append({"t": e.upper(), "c": "g" if e in S.LOSSLESS or e in ("epub", "m4b") else ""})
        brs = [f["bitRate"] for f in g["files"] if f.get("bitRate")]
        if brs and not exts & S.LOSSLESS:
            tags.append({"t": f"{max(set(brs), key=brs.count)} kbps", "c": ""})
        bd = [f for f in g["files"] if (f.get("bitDepth") or 0) >= 24]
        if bd and not any(t["t"] == "Hi-Res" for t in tags):
            tags.append({"t": f"{bd[0]['bitDepth']}/{round((bd[0].get('sampleRate') or 0) / 1000)}", "c": "q"})
        out.append({
            "src": "slsk", "title": title, "clean": info["clean"], "year": info.get("year"),
            "season": info.get("season"), "episode": info.get("episode"), "path": g["dir"],
            "user": g["user"], "dir": g["dir"], "tags": tags, "size": g["size"], "files": len(g["files"]),
            "slot": g["slot"], "speed": g["speed"], "queue": g["queue"], "locked": g["locked"], "cat": gcat,
            "route": detect_route(g["dir"], gcat, exts),
            "sport": sport_info(title) if detect_route(g["dir"], gcat, exts) == "sports" else None,
            "rel": relevance(q, text), "single": single,
            "ref": "s:" + json.dumps([g["user"], g["dir"], [f["filename"] for f in g["files"]] if single else None]),
            "_files": g["files"],
        })
    # identical folders shared by several users -> one card with mirrors
    merged, by = [], {}
    for it in out:
        k = (S.norm(it["title"]), it["files"], round(it["size"] / 1e5))
        if k in by:
            o = by[k]
            o["mirrors"] = o.get("mirrors", 0) + 1
            o.setdefault("alts", []).append({"user": it["user"], "dir": it["dir"], "slot": it["slot"], "speed": it["speed"],
                                             "queue": it["queue"], "ref": it["ref"]})
            if (it["slot"], it["speed"]) > (o["slot"], o["speed"]) and not it["locked"]:
                for f in ("user", "dir", "slot", "speed", "queue", "ref", "path", "locked"):
                    o[f] = it[f]
            continue
        by[k] = it
        merged.append(it)
    return merged


def slsk_search(text, job, key):
    """One Soulseek search, sharing the album finder's start lock (slskd 429s on parallel starts)."""
    job["progress"][key] = {"responses": 0, "files": 0, "done": False}
    try:
        res = S.run_search(text, job)
        job.pop("_slsk_err", None)
        return res
    except S.SearchCancelled:
        raise
    except Exception as e:
        print("slsk search failed", text, e, flush=True)
        job["progress"][key]["done"] = True
        job["progress"][key]["error"] = str(e)
        job["_slsk_err"] = str(e)
        return []


# ---------------------------------------------------------------- scoring
def health(it):
    if it["src"] == "torrent":
        s = it["seeders"]
        return 0 if s <= 0 else min(1.0, 0.25 + 0.75 * (min(s, 200) ** 0.5) / 14.1)
    if it["src"] == "yt":
        return ytsrc.health(it)
    if it.get("locked"):
        return 0
    if it["src"] == "dc":
        sp = min(it.get("speed") or 0, 5_000_000) / 5_000_000
        return min(1.0, (0.5 if it.get("slot") else 0.2) + 0.3 * sp + min(0.2, 0.05 * (it.get("sources") or 1)))
    sp = min(it.get("speed") or 0, 5_000_000) / 5_000_000
    return min(1.0, (0.55 if it.get("slot") else 0.15) + 0.35 * sp + (0.1 if it.get("queue", 0) < 5 else 0))


QUAL_BONUS = {"2160p": 6, "1080p": 8, "Remux": 4, "BluRay": 5, "WEB-DL": 4, "FLAC": 6, "Hi-Res": 5, "EPUB": 5, "M4B": 5,
              "Unabridged": 3, "DV only — no HDR10, may not play": -40, "CAM": -25, "Abridged": -6, "480p": -3}


def score(it, q, want=None):
    rel = it.get("rel", 1.0)
    sc = 70 * min(rel, 1.0) + 10 * max(0, rel - 1.0) * 10 + 22 * health(it)
    sc += sum(QUAL_BONUS.get(t["t"], 0) for t in it["tags"])
    if want and want.get("year") and it.get("year"):
        ys = want.get("years") or [want["year"]]
        sc += 6 if it["year"] in ys else 2 if min(abs(it["year"] - y) for y in ys) == 1 else -8
    if want and want.get("season") and it.get("season"):
        sc += 8 if it["season"] == want["season"] else -15
        if want.get("episode") and it.get("episode"):
            sc += 6 if it["episode"] == want["episode"] else -12
    if it["src"] == "torrent" and it["seeders"] == 0:
        sc -= 20
    if want and want.get("imdb") and it.get("imdb"):
        sc += 15 if int(str(want["imdb"])[2:]) == int(it["imdb"]) else -30
    return round(sc, 1)


# ---------------------------------------------------------------- IMDb links
IMDB_RX = re.compile(r"\b(tt\d{6,9})\b")


def imdb_lookup(tt):
    """IMDb's public suggestion endpoint: title, year, type, poster for a tt id (no key)."""
    def get():
        d = S.http_json(f"https://v3.sg.media-imdb.com/suggestion/x/{tt}.json", timeout=15) or {}
        for x in d.get("d", []):
            if x.get("id") == tt:
                return {"id": tt, "title": x.get("l"), "year": x.get("y"), "type": x.get("qid") or x.get("q"),
                        "kind": x.get("q"), "stars": x.get("s"), "poster": (x.get("i") or {}).get("imageUrl", "")}
        return None
    return S.cached("imdb" + tt, get)


# ---------------------------------------------------------------- original titles (Wikidata)
WD_API = "https://www.wikidata.org/w/api.php"
RU_COUNTRIES = {"Q159", "Q15180", "Q34266", "Q2184"}      # Russia, Soviet Union, Russian Empire, Russian SFSR
LANG_CODE = {"Q7737": "ru", "Q150": "fr", "Q652": "it", "Q1321": "es", "Q188": "de", "Q5287": "ja", "Q9176": "ko", "Q7913": "ro",
             "Q809": "pl", "Q9168": "fa", "Q256": "tr", "Q1568": "hi", "Q5146": "pt", "Q7411": "nl", "Q9027": "sv", "Q9035": "da",
             "Q9043": "no", "Q1412": "fi", "Q8641": "uk", "Q9056": "cs", "Q9067": "hu", "Q36510": "el", "Q727694": "zh"}
SEARCHABLE = re.compile(r"^[\s\d\W_A-Za-zÀ-ɏЀ-ӿ]+$")    # Latin or Cyrillic script (what our trackers index)


def film_titles(tt):
    """Wikidata: a film's original title (P1476, in its original language) and, for Russian/Soviet films, its Russian title."""
    def get():
        h = {"User-Agent": films.UA}
        s = S.http_json(WD_API + "?" + urllib.parse.urlencode({"action": "query", "list": "search", "format": "json", "srlimit": 1,
                                                               "srsearch": f"haswbstatement:P345={tt}"}), headers=h, timeout=15) or {}
        hits = (s.get("query") or {}).get("search") or []
        if not hits:
            return {}
        qid = hits[0]["title"]
        e = S.http_json(WD_API + "?" + urllib.parse.urlencode({"action": "wbgetentities", "ids": qid, "props": "labels|claims",
                                                               "languages": "ru|en", "format": "json"}), headers=h, timeout=20) or {}
        ent = (e.get("entities") or {}).get(qid) or {}
        cl = ent.get("claims") or {}

        def vals(p):
            return [((c.get("mainsnak") or {}).get("datavalue") or {}).get("value") for c in cl.get(p, []) if c.get("rank") != "deprecated"]
        langs = [v.get("id") for v in vals("P364") if isinstance(v, dict)]
        countries = [v.get("id") for v in vals("P495") if isinstance(v, dict)]
        titles = [v for v in vals("P1476") if isinstance(v, dict) and v.get("text")]
        codes = [LANG_CODE[l] for l in langs if l in LANG_CODE]
        orig = next((t for t in titles if t.get("language") in codes), titles[0] if titles else None)
        russian = "Q7737" in langs or bool(set(countries) & RU_COUNTRIES)
        ru = ((ent.get("labels") or {}).get("ru") or {}).get("value") if russian else None
        ys = [int(v["time"][1:5]) for v in vals("P577") if isinstance(v, dict) and re.match(r"\+\d{4}-", v.get("time") or "")]
        return {"qid": qid, "original": orig and orig["text"], "orig_lang": orig and orig.get("language"), "year": min(ys) if ys else None,
                "ru": ru if ru and HAS_CYR.search(ru) else None, "russian": russian}
    try:
        return S.cached("wdtitles2:" + tt, get) or {}
    except Exception as e:
        print("film_titles", tt, e, flush=True)
        return {}


def _tkey(s):
    return re.sub(r"[\W_]+", " ", (s or "").casefold()).strip()


def alt_queries(imdb):
    """Extra searches for a film: its original title, plus the Cyrillic title of a Russian/Soviet film (RuTracker/Rutor list those).
    Returns (shown, extra): extra = the same Cyrillic title with the year before, since Russian sites give the production year
    ([1979, СССР…]) where IMDb/Wikidata give the premiere (1980)."""
    t = film_titles(imdb["id"])
    tv = (imdb.get("type") or "").startswith("tv") and imdb.get("type") not in ("tvMovie", "tvSpecial")
    years = [y for y in (t.get("year"), imdb.get("year")) if isinstance(y, int)]
    year = None if tv or not years else min(years)
    rest = imdb.get("rest") or ""
    seen, shown, extra = {_tkey(imdb.get("title"))}, [], []
    for name in (t.get("original"), t.get("ru")):
        if not name or not SEARCHABLE.match(name) or _tkey(name) in seen:
            continue
        seen.add(_tkey(name))
        shown.append(" ".join(x for x in [name, str(year or ""), rest] if x))
        if year and HAS_CYR.search(name):
            extra.append(" ".join(x for x in [name, str(year - 1), rest] if x))
    return shown, extra


# ---------------------------------------------------------------- VHS rip finder
# strong = the name says the video was captured from a tape; weak = just the word "VHS" somewhere
VHS_STRONG = re.compile(r"vhs[ ._-]?rip|rip[ ._-]?(from|of)[ ._-]?vhs|from[ ._-]?(a[ ._-]?)?vhs|vhs[ ._-]?(transfer|capture|cap|digiti[sz]|master|tape|source)|"
                        r"(tape|vcr)[ ._-]?(transfer|capture|rip)|betamax|s-?vhs|vhs-?c\b|\b(pal|ntsc|secam)[ ._-]?vhs|vhs[ ._-]?(pal|ntsc|secam)|"
                        r"оцифровк|с[ ._-]?(видео)?кассет|vhs-?рип|рип[ ._-]?с[ ._-]?vhs", re.I)
VHS_WEAK = re.compile(r"(?<![a-z/])vhs(?![a-z/])", re.I)
VHS_NOT = re.compile(r"\b(cover|covers|scan|scans|artwork|box ?art|poster|trailer|trailers)\b", re.I)
VHS_EXTRA = re.compile(r"\b(opening|closing)[ ._-]?(to|of)\b|\bpreviews\b|\bcommercials?\b|\bbumpers?\b", re.I)
VHS_DIGITAL = re.compile(r"\b(dvd-?rip|dvd[59]?|blu-?ray|bdrip|brrip|web-?dl|web-?rip|hdtv|remux)\b", re.I)
VHS_WORDS = re.compile(r"\b(vhs[ ._-]?rips?|vhs|tape[ ._-]?rip|rip)\b", re.I)


def vhs_evidence(it):
    """0 = no sign of a tape source, 1 = says VHS, 2 = says it was ripped/captured from a tape."""
    text = " ".join([it.get("title") or "", it.get("path") or ""] +
                    [f.get("filename", "") for f in (it.get("_files") or [])[:30]])
    flat = re.sub(r"[._]+", " ", text)
    if VHS_STRONG.search(flat):
        return 2
    if VHS_WEAK.search(flat) and not VHS_NOT.search(flat):
        return 1
    return 0


def vhs_filter(items, want=None):
    out, wy = [], (want or {}).get("year")
    for it in items:
        ev = vhs_evidence(it)
        if not ev:
            continue
        if wy and it.get("year") and abs(it["year"] - wy) > 1:      # the title was searched without its year
            continue
        bonus, warn = (22 if ev == 2 else 10), None
        flat = re.sub(r"[._]+", " ", (it.get("title") or "") + " " + (it.get("path") or ""))
        if VHS_EXTRA.search(flat):
            bonus, warn = bonus - 30, "only the tape's intro/ads"
        elif ev == 1 and VHS_DIGITAL.search(flat):
            bonus, warn = bonus - 14, "video looks digital (VHS may be just the audio)"
        if wy and not it.get("year"):
            bonus -= 6
        it["score"] = round(it["score"] + bonus, 1)
        it["vhs"] = ev
        it["tags"] = [{"t": "📼 VHS source stated" if ev == 2 else "📼 says VHS", "c": "g" if ev == 2 else ""}] + \
                     ([{"t": "⚠ " + warn, "c": "w"}] if warn else []) + \
                     [t for t in it["tags"] if t["t"] != "VHS" and not t["t"].startswith(("📼", "⚠"))]
        out.append(it)
    strong = sum(1 for i in out if i["vhs"] == 2)
    if not out:
        note = "No VHS rips found for this title — every copy found was a DVD/Blu-ray/web source." if items else ""
    else:
        note = f"{len(out)} VHS copies ({strong} say they were ripped from tape) — {len(items) - len(out)} non-VHS copies hidden."
    return out, note


# ---------------------------------------------------------------- jobs
JOBS = {}


def new_job(q, cat, src, imdb=None, filt=None, vhs=False, finder=None, yt=False):
    jid = uuid.uuid4().hex[:12]
    JOBS[jid] = {"id": jid, "q": q, "cat": cat, "src": src, "state": "running", "stage": "Starting…", "progress": {},
                 "torrent": {"state": "pending"}, "slsk": {"state": "pending"}, "dc": {"state": "pending"}, "yt": {"state": "pending"}, "yt_on": bool(yt), "results": [], "created": time.time(),
                 "want": {}, "indexers": [], "imdb": imdb, "_filt": filt, "vhs": vhs, "finder": finder,
                 "errors": [], "cancelled": False, "_t": [], "_s": [], "_d": [], "_y": []}
    for k in [k for k, v in list(JOBS.items()) if time.time() - v["created"] > 2 * 3600]:
        JOBS.pop(k, None)
    threading.Thread(target=run_job_safe, args=(jid,), daemon=True).start()
    return jid


def publish(job):
    items = job["_t"] + job["_s"] + job.get("_d", []) + job.get("_y", [])
    for it in items:
        it["score"] = score(it, job["q"], job["want"])
    items = [it for it in items if it.get("rel", 1) >= 0.5 or len(tokens(job["q"])) == 0]
    if job.get("_filt"):          # e.g. the music hub's format / decade filters
        items, note = job["_filt"](items)
        job["note"] = note
    items.sort(key=lambda x: -x["score"])
    for it in items[:400]:
        if "lib" not in it:
            hit = in_library(it["clean"], it.get("year"), it["cat"])
            it["lib"] = hit and {"name": hit["name"], "path": hit["path"], "kind": hit["kind"]}
    job["results"] = [{k: v for k, v in it.items() if not k.startswith("_")} for it in items[:400]]
    job["counts"] = {"torrent": len(job["_t"]), "slsk": len(job["_s"]), "dc": len(job.get("_d", [])), "yt": len(job.get("_y", []))}


def run_job_safe(jid):
    job = JOBS[jid]
    try:
        run_job(jid)
    except S.SearchCancelled:
        pass
    except Exception as e:
        import traceback; traceback.print_exc()
        job["errors"].append(str(e) or e.__class__.__name__)
    finally:
        job["_closed"] = True
        for part in ("torrent", "slsk", "dc", "yt"):
            if job.get(part, {}).get("state") in ("pending", "running"):
                job[part] = dict(job[part], state="cancelled" if job.get("cancelled") else "error")
        job["state"] = "cancelled" if job.get("cancelled") else "done"
        job["stage"] = "Cancelled" if job.get("cancelled") else "Done"
        for it in job.get("_s", []):
            it.pop("_files", None)      # finished jobs don't need the raw file lists in memory


def run_job(jid):
    job = JOBS[jid]
    q, cat, src = job["q"], job["cat"], job["src"]
    job["_t"], job["_s"], job["_d"], job["_y"] = [], [], [], []
    info = parse_release(q)
    job["want"] = {k: info.get(k) for k in ("year", "season", "episode") if info.get(k)}
    if job.get("imdb"):
        job["want"]["imdb"] = job["imdb"]["id"]
    if job.get("vhs"):
        job["_filt"] = lambda items: vhs_filter(items, job["want"])
    qbare = re.sub(r"\s+", " ", YEAR_RX.sub(" ", q)).strip() if job.get("vhs") and info.get("year") else q   # "[1979, VHSRip]" titles miss "alien 1979"
    lock = threading.Lock()
    alt = {"ev": threading.Event(), "qs": [], "show": []}      # original / Cyrillic titles, looked up while the main search runs

    def resolve_alt():
        try:
            if job.get("imdb") and not job.get("finder"):
                shown, extra = alt_queries(job["imdb"])
                alt["show"], alt["qs"] = shown, shown + extra
                wy = film_titles(job["imdb"]["id"]).get("year")
                if wy and job["want"].get("year") and wy != job["want"]["year"]:
                    job["want"]["years"] = [job["want"]["year"], wy]
                if shown:
                    job["alt"] = shown
        except Exception as e:
            print("alt titles", e, flush=True)
        finally:
            alt["ev"].set()
    threading.Thread(target=resolve_alt, daemon=True).start()

    def alt_variants(a):
        if not job.get("vhs"):
            return [a]
        ab = re.sub(r"\s+", " ", YEAR_RX.sub(" ", a)).strip()
        return [f"{ab} VHSRip", a]

    def alt_rel(it, text):
        for a in alt["qs"]:
            it["rel"] = max(it.get("rel", 0), relevance(a, text))

    def do_torrents():
        job["torrent"] = {"state": "running"}
        tz = CATS[cat]["tz"] if cat in CATS else ALL_TZ
        only = CATS.get(cat, {}).get("trackers")       # a category limited to specific trackers
        raw = []
        total = len(only) if only else (len([x for x in _indexers["list"] if x["id"] and x["id"] not in PRIVATE_IX]) or 1)
        answered = set()

        def build():
            uniq = {}
            for r in raw:       # VHS mode asks several queries: the same hit can come back more than once
                uniq.setdefault((r.get("TrackerId"), r.get("Guid") or r.get("Link") or r.get("Title")), r)
            items = [torrent_item(r, q) for r in uniq.values()]
            for it in items:
                alt_rel(it, it["title"])
            items = dedupe_torrents(items)
            if cat in CATS and cat != "other":
                items = [i for i in items if i["cat"] == cat or (cat == "games" and i["tz"] == 4050)] or items
            return items

        def on_part(res, ix):
            if job.get("_closed") or job.get("cancelled"):
                return
            with lock:
                raw.extend(res)
                answered.add(ix)
                job["_t"] = build()
                job["torrent"] = {"state": "running", "answered": len(answered), "total": total, "raw": len(raw)}
                publish(job)

        def run_alts():
            nonlocal total
            alt["ev"].wait(25)
            aqs = list(dict.fromkeys(v for a in alt["qs"] for v in alt_variants(a)))      # VHS mode drops the year: no duplicate asks
            if not aqs:
                return
            with lock:
                total += (len(only) if only else len([x for x in _indexers["list"] if x["id"] and x["id"] not in PRIVATE_IX])) * len(aqs)
            ths = [threading.Thread(target=fan_out, args=(aq, tz, only), kwargs={"deadline": 40, "on_part": lambda r, ix, n=n: on_part(r, ("alt", n, ix))},
                                    daemon=True) for n, aq in enumerate(aqs)]
            for t in ths:
                t.start()
            for t in ths:
                t.join(50)
        alt_th = threading.Thread(target=run_alts, daemon=True)
        alt_th.start()
        try:
            qs_ = None
            if job.get("vhs"):
                qs_ = [f"{qbare} VHSRip".strip(), f"{qbare} VHS".strip()] + ([q] if q else [])
            elif job.get("finder"):
                qs_ = finder_queries(job["finder"])     # league, + team name/code, + date / week variants
            if qs_:
                total *= len(qs_)
                outs = list(SUBPOOL.map(lambda x: fan_out(x[1], tz, only, deadline=40, on_part=lambda r, ix, n=x[0]: on_part(r, (n, ix))), enumerate(qs_)))
                status = {}
                for _, stt in outs:
                    for k, v in stt.items():
                        if "error" not in v or k not in status:
                            status[k] = v
            else:
                _, status = fan_out(q, tz, only, deadline=40, on_part=on_part)
        except Exception as e:
            job["torrent"] = {"state": "error", "error": str(e)}
            job["errors"].append(f"Torrent sites: {e}")
            return
        alt_th.join(80)
        job["indexers"] = _indexers["list"]
        with lock:
            items = job["_t"] = build()
            publish(job)
        slow = [next((x["name"] for x in _indexers["list"] if x["id"] == i), i) for i, v in status.items() if "error" in v]
        job["torrent"] = {"state": "done", "raw": len(raw), "unique": len(items), "skipped": slow}

    def do_slsk():
        job["slsk"] = {"state": "running"}
        terms = [re.sub(r"[^\w\s'-]+", " ", q).strip()]
        if job.get("vhs"):
            tb = re.sub(r"[^\w\s'-]+", " ", qbare).strip()
            terms = [f"{tb} vhs".strip(), f"{tb} vhsrip".strip()] + ([terms[0]] if terms[0] else [])
        terms = [re.sub(r"\s+", " ", t) for t in terms if t]
        resp = []
        for t in terms:
            resp += slsk_search(t, job, t)
        alt["ev"].wait(15)
        for a in alt["show"]:
            for v in alt_variants(a):
                t = re.sub(r"\s+", " ", re.sub(r"[^\w\s'-]+", " ", v)).strip()
                if job.get("vhs") and t.endswith(" VHSRip"):
                    t = t[:-7] + " vhs"
                if t and t not in terms:
                    terms.append(t)
                    resp += slsk_search(t, job, t)
        if job.get("_slsk_err") and not resp:
            job["slsk"] = {"state": "error", "error": job["_slsk_err"]}
            job["errors"].append("Soulseek: " + job["_slsk_err"])
            return
        if not resp and len(tokens(q)) >= 2:
            fb = S.wildcard_term(terms[0], {"artist": None, "title": None, "raw": q})
            if fb and fb != terms[0]:
                job["stage"] = f"Soulseek returned nothing — retrying as “{fb}”"
                resp += slsk_search(fb, job, fb)
        items = slsk_groups(q, resp, cat)
        for it in items:
            alt_rel(it, it["dir"] + " " + (it["title"] if it.get("single") else ""))
        with lock:
            job["_s"] = items
            publish(job)
        job["slsk"] = {"state": "done", "responses": len(resp), "folders": len(items)}

    def do_dc():
        job["dc"] = {"state": "running"}
        try:
            terms = [q] if not job.get("vhs") else [f"{qbare} vhs"]
            rs = []
            for t in terms:
                rs += dcpp.search(t, job, "dc:" + t)
            items = dcpp.groups(q, rs, cat)
            for it in items:
                alt_rel(it, it["dir"] + " " + (it["title"] if it.get("single") else ""))
            with lock:
                job["_d"] = items
                publish(job)
            job["dc"] = {"state": "done", "results": len(rs), "folders": len(items),
                         "reachable": sum(1 for it in items if not it.get("unreachable"))}
        except Exception as e:
            job["dc"] = {"state": "error", "error": str(e)}
            job["errors"].append("DC++: " + str(e))

    def do_yt():
        job["yt"] = {"state": "running"}
        try:
            items = ytsrc.search(q if not job.get("vhs") else qbare, cat, bool(job.get("vhs")), job)
            for it in items:
                if "y:" in it["ref"] and not it.get("_pl"):
                    alt_rel(it, it["title"])
            with lock:
                job["_y"] = items
                publish(job)
            job["yt"] = {"state": "done", "results": len(items)}
        except Exception as e:
            job["yt"] = {"state": "error", "error": str(e)[:200]}
            job["errors"].append("YouTube: " + str(e)[:200])

    futs = []
    if (src == "yt" or src == "all" and job.get("yt_on")) and ytsrc.ENABLED and not job.get("finder"):
        futs.append(POOL.submit(do_yt))
    else:
        job["yt"] = {"state": "off"}
    if src in ("all", "torrent") and S.JACKETT and S.JACKETT_KEY:
        futs.append(POOL.submit(do_torrents))
    else:
        job["torrent"] = {"state": "off"}
    if src in ("all", "slsk"):
        futs.append(POOL.submit(do_slsk))
    else:
        job["slsk"] = {"state": "off"}
    if src in ("all", "dc") and dcpp.ENABLED and not job.get("finder") and cat != "sports":
        futs.append(POOL.submit(do_dc))
    else:
        job["dc"] = {"state": "off"}
    job["stage"] = "Searching…"
    for f in futs:
        try:
            f.result(timeout=900)        # Soulseek can wait on the speed limit for minutes
        except S.SearchCancelled:
            pass
        except Exception as e:
            import traceback; traceback.print_exc()
            job["errors"].append(str(e) or e.__class__.__name__)
    with lock:
        publish(job)


def job_view(jid, h=None):
    job = JOBS.get(jid)
    if not job:
        return None
    snap = {k: v for k, v in dict(job).items() if not k.startswith("_")}
    try:
        data = json.dumps(snap, default=str)
    except RuntimeError:           # a worker changed a nested list mid-dump: try once more
        data = json.dumps({k: v for k, v in dict(job).items() if not k.startswith("_")}, default=str)
        snap = json.loads(data)
    hh = __import__("hashlib").md5(data.encode()).hexdigest()[:12]
    if h and h == hh:
        return {"unchanged": True, "h": hh, "state": snap.get("state")}
    snap["h"] = hh
    return snap


# ---------------------------------------------------------------- browse
def browse(cat, sub=None, tracker=None, q=""):
    c = CATS.get(cat)
    tz = [int(sub)] if sub else (c["tz"] if c else ALL_TZ)
    only = (c or {}).get("trackers")
    if tracker in PRIVATE_IX and not only:
        tracker = None          # private indexers are never browsed
    d = jackett_cached(q or "", tz, only or ([tracker] if tracker else None), ttl=900 if not q else 300)
    items = dedupe_torrents([torrent_item(r, q if q else None) for r in d.get("Results", [])])
    if c and not sub and cat != "other":
        items = [i for i in items if i["cat"] == cat or (cat == "games" and i["tz"] == 4050)] or items
    for it in items:
        it["score"] = score(it, q, {}) if q else it["seeders"]
    for it in items[:300]:
        hit = in_library(it["clean"], it.get("year"), it["cat"])
        it["lib"] = hit and {"name": hit["name"], "path": hit["path"], "kind": hit["kind"]}
    trackers = sorted({(i["trackerId"], i["tracker"]) for i in items if i["trackerId"]}, key=lambda x: x[1] or "")
    skipped = [next((x["name"] for x in _indexers["list"] if x["id"] == i), i) for i, v in d.get("status", {}).items() if "error" in v]
    return {"results": items[:300], "trackers": [{"id": a, "name": b} for a, b in trackers],
            "indexers": _indexers["list"], "skipped": skipped}


# ---------------------------------------------------------------- detail + connections
def resolve(ref):
    if not ref:
        raise ValueError("missing ref")
    if ref.startswith("t:"):
        with LINK_LOCK:
            e = LINKS.get(ref[2:])
        if not e:
            raise ValueError("this result expired — search again")
        return "torrent", e["link"]
    if ref.startswith("s:"):
        user, d, files = json.loads(ref[2:])
        return "slsk", (user, d, files)
    if ref.startswith("d:"):
        return "dc", dcpp.parse_ref(ref)
    if ref.startswith("y:"):
        return "yt", ytsrc.parse_ref(ref)
    raise ValueError("bad ref")


def browse_dir(user, d):
    listing = S.slskd.call(f"/api/v0/users/{urllib.parse.quote(user)}/directory", "POST", {"directory": d}, timeout=30)
    return [dict(f, filename=d + "\\" + f["filename"]) for x in (listing or []) for f in x.get("files", [])]


def detail(b):
    kind, val = resolve(b.get("ref"))
    if kind == "dc":
        return dcpp.detail(val)
    if kind == "yt":
        return ytsrc.detail(val)
    out = {"kind": kind}
    if kind == "torrent":
        flink = b.get("flink")
        link = val
        if flink:
            try:
                link = resolve(flink)[1]
            except ValueError:
                pass
        if link.startswith("magnet:"):
            out["files"], out["note"] = None, "Magnet link — the file list is only known once qBittorrent fetches it."
        else:
            try:
                fl = S.torrent_files(link)
                out["files"] = fl
                if fl is None:
                    out["note"] = "This indexer hands out a magnet link — no file list before download."
            except Exception as e:
                out["files"], out["note"] = None, f"Couldn't fetch the .torrent: {e}"
    else:
        user, d, files = val
        try:
            fl = browse_dir(user, d)
            out["files"] = [{"path": f["filename"].rpartition("\\")[2], "size": f.get("size", 0), "bitRate": f.get("bitRate"),
                             "length": f.get("length")} for f in fl]
        except Exception as e:
            out["files"], out["note"] = None, f"Couldn't browse {user}: {e}"
        out["user"], out["dir"] = user, d
    return out


# ---------------------------------------------------------------- user shares
_users = {}


def user_shares(u):
    hit = _users.get(u)
    if hit and time.time() - hit["t"] < 1800:
        return hit
    d = S.slskd.call(f"/api/v0/users/{urllib.parse.quote(u)}/browse", timeout=120) or {}
    dirs = []
    for x in (d.get("directories") or []) + (d.get("lockedDirectories") or []):
        fs = x.get("files") or []
        exts = {ext_of(f.get("filename", "")) for f in fs}
        dirs.append({"name": x.get("name"), "count": x.get("fileCount", len(fs)), "size": sum(f.get("size", 0) for f in fs),
                     "cat": guess_cat_from_files(exts - {"jpg", "jpeg", "png", "nfo", "txt", "log", "cue", "m3u"}),
                     "files": [{"filename": f.get("filename"), "size": f.get("size", 0), "bitRate": f.get("bitRate"),
                                "length": f.get("length")} for f in fs]})
    info = {}
    try:
        info = S.slskd.call(f"/api/v0/users/{urllib.parse.quote(u)}/info", timeout=20) or {}
    except Exception:
        pass
    hit = {"t": time.time(), "dirs": dirs, "info": {"slots": info.get("uploadSlots"), "free": info.get("hasFreeUploadSlot"),
                                                    "queue": info.get("queueLength"), "desc": (info.get("description") or "")[:500]}}
    _users[u] = hit
    if len(_users) > 30:
        _users.pop(min(_users, key=lambda k: _users[k]["t"]), None)
    return hit


def user_view(u):
    h = user_shares(u)
    return {"user": u, "info": h["info"], "dirs": [{k: v for k, v in x.items() if k != "files"} for x in h["dirs"]],
            "total": sum(x["count"] for x in h["dirs"]), "size": sum(x["size"] for x in h["dirs"])}


def user_dir(u, d):
    h = user_shares(u)
    for x in h["dirs"]:
        if x["name"] == d:
            return {"dir": d, "files": [dict(f, filename=f["filename"].rpartition("\\")[2] or f["filename"]) for f in x["files"]]}
    raise ValueError("folder not found (share list refreshed?)")


# ---------------------------------------------------------------- grab (download, routed)
_cats_ready = set()


def qbit_category(cat):
    c = CATS.get(cat) or CATS["other"]
    name = c.get("qcat") or ("ss-" + cat if cat in CATS else "ss-other")
    if name not in _cats_ready:
        data = {"category": name, "savePath": c["save"], "downloadPathEnabled": "false"} if c.get("direct") or not INCOMPLETE_DIR else \
               {"category": name, "savePath": c["save"], "downloadPathEnabled": "true", "downloadPath": INCOMPLETE_DIR}
        try:
            S.qbit.call("/api/v2/torrents/createCategory", data)
        except urllib.error.HTTPError as e:
            if e.code != 409:
                raise
            S.qbit.call("/api/v2/torrents/editCategory", data)
        _cats_ready.add(name)
    return name, c


def grab(b):
    kind, val = resolve(b.get("ref"))
    if b.get("reel"):
        reel.mark(b.get("title") or "")
    cat = b.get("cat") if b.get("cat") in CATS else "other"
    title = b.get("title") or ""
    if kind == "torrent":
        name, c = qbit_category(cat)
        prio = True             # 2026-11-26: every Get is starred automatically (makes room if 3 are starred)
        prio_make_room(1)
        st = S.qbit.add(val, name, PRIO_TAG if prio else None)
        if prio:
            POOL.submit(_prio_soon)
        return {"ok": True, "status": st, "where": c["dest"], "via": "qBittorrent", "category": name, "prio": prio}
    if kind == "yt":
        r = ytsrc.grab(val, cat, title)
        remember_intent(r["folder"], cat, title)
        r["where"] = CATS.get(cat, CATS["other"])["dest"]
        return r
    if kind == "dc":
        sel = [{"name": f["path"].rsplit("/", 1)[-1], "size": f.get("size", 0)} for f in (b.get("files") or [])] or None
        r = dcpp.grab(val, sel, cat, title)
        remember_intent(r["folder"], cat, title)
        r["where"] = CATS.get(cat, CATS["other"])["dest"]
        return r
    user, d, files = val
    sel = b.get("files")        # explicit subset from the detail view
    if sel:
        fl = [{"filename": d + "\\" + f["path"] if "\\" not in f["path"] else f["path"], "size": f["size"]} for f in sel]
    elif files:
        fl = None
        try:
            fl = [f for f in browse_dir(user, d) if f["filename"] in set(files)]
        except Exception:
            pass
        fl = fl or [{"filename": f, "size": 0} for f in files]
    else:
        fl = None
    n = S.download(user, d, fl)
    folder = [p for p in d.split("\\") if p][-1] if d else ""
    remember_intent(folder, cat, title)
    return {"ok": True, "queued": n, "where": CATS.get(cat, CATS["other"])["dest"], "via": "Soulseek", "folder": folder}


def reroute(b):
    """Send one download through another pipeline (and optionally run that pipeline right away)."""
    cat = b.get("cat") if b.get("cat") in CATS else None
    if not cat:
        raise ValueError("unknown pipeline")
    label = CATS[cat]["label"]
    if b.get("kind") == "torrent":
        h = (b.get("hash") or "").lower()
        if not re.fullmatch(r"[0-9a-f]{40}", h):
            raise ValueError("bad torrent hash")
        t = next((x for x in (qbit_get("/api/v2/torrents/info", {"hashes": h}) or [])), None)
        if not t:
            raise ValueError("torrent not found")
        sp = (t.get("save_path") or "").rstrip("/")
        filed = t.get("progress", 0) >= 1 and not sp.startswith(STAGING)
        name, c = qbit_category(cat)
        where = c["dest"]
        if filed and torrent_route(t) == cat:
            pass                                # already where this pipeline puts it: Sync just re-runs the pipeline
        elif PROTECTED_PATHS and sp.startswith(PROTECTED_PATHS):
            raise ValueError("this torrent seeds from a protected library folder; moving it would break the library")
        else:
            S.qbit.call("/api/v2/torrents/setCategory", {"hashes": h, "category": name})
            S.qbit.call("/api/v2/torrents/setAutoManagement", {"hashes": h, "enable": "true"})   # qBit moves the data, seeding continues
            remember_intent(t.get("name") or "", cat, b.get("title") or t.get("name") or "")
    elif b.get("kind") == "slsk":
        folder = b.get("folder") or ""
        if not folder:
            raise ValueError("missing folder")
        remember_intent(folder, cat, b.get("title") or folder)
        where = CATS[cat]["dest"]
    else:
        raise ValueError("unknown download kind")
    synced = False
    if b.get("sync"):
        if cat == "sports":
            _save("sports-request", {"t": time.time()})
        else:
            _save("sync-request", {"subs": False, "max": 20, "t": time.time()})
        synced = True
    return {"ok": True, "pipeline": label, "where": where, "synced": synced}


# ---------------------------------------------------------------- downloads dashboard
def qbit_get(path, params=None):
    """GET against qBit using the shared session (QBit._req is POST-only)."""
    url = S.QBIT + path + ("?" + urllib.parse.urlencode(params) if params else "")
    for attempt in (0, 1):
        if not S.qbit.cookie:
            S.qbit.call("/api/v2/app/version", {})     # logs in
        req = urllib.request.Request(url, headers={"User-Agent": S.UA, "Referer": S.QBIT, "Cookie": S.qbit.cookie or ""})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                raw = r.read()
                return json.loads(raw) if raw.strip() else None
        except urllib.error.HTTPError as e:
            if e.code == 403 and attempt == 0:
                S.qbit.cookie = None
                continue
            raise


TSTATE = {"downloading": "Downloading", "stalledDL": "Stalled", "metaDL": "Fetching metadata", "forcedDL": "Downloading",
          "queuedDL": "Queued", "pausedDL": "Paused", "stoppedDL": "Paused", "checkingDL": "Checking", "uploading": "Seeding",
          "stalledUP": "Seeding", "forcedUP": "Seeding", "queuedUP": "Done", "pausedUP": "Done", "stoppedUP": "Done",
          "checkingUP": "Checking", "missingFiles": "Filed away", "error": "Error", "moving": "Moving", "allocating": "Allocating",
          "checkingResumeData": "Checking"}


# ---------------------------------------------------------------- torrent priority (max 3), AUTOMATIC since 2026-11-26
# A torrent tagged PRIO_TAG gets the line: force-started, top of the queue, unlimited. Every other UNFINISHED torrent is
# held to THROTTLE B/s download (tag THR_TAG, undone when nothing is starred); finished torrents are never limited, so
# seeding is untouched.
# Every Get is starred (making room by un-starring the weakest automatic star); whenever fewer than 3 starred torrents
# are downloading, the unfinished torrent with the most connected seeders is starred (tag AUTO_TAG). A starred torrent
# with no seeders and no speed for 30 min loses its star (cooldown 2 h) so the line never sits on a dead swarm.
# Torrents you paused are left alone. prio_apply() runs every 10 s.
PRIO_TAG, THR_TAG, AUTO_TAG, PRIO_MAX, THROTTLE = "priority", "ss-throttled", "ss-auto", 3, 10 * 1024
STALL_S, COOL_S = 30 * 60, 2 * 3600
_prio_lock = threading.Lock()
_stall, _cool = {}, {}
_IDLE = ("pausedDL", "stoppedDL", "error", "missingFiles", "checkingDL", "checkingResumeData", "moving")


def _qpost(path, data):
    try:
        S.qbit.call(path, data)
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise


def _tags(t):
    return {x.strip() for x in (t.get("tags") or "").split(",") if x.strip()}


def _unstar(ts, why=""):
    if not ts: return
    h = "|".join(t["hash"] for t in ts)
    _qpost("/api/v2/torrents/setForceStart", {"hashes": h, "value": "false"})
    _qpost("/api/v2/torrents/removeTags", {"hashes": h, "tags": f"{PRIO_TAG},{AUTO_TAG}"})
    if why: print(f"priority: un-starred {len(ts)} ({why}): " + ", ".join(t.get("name", "")[:40] for t in ts), flush=True)


def prio_make_room(adding):
    """free stars for `adding` new ones: un-star the weakest (automatic first, then fewest seeders)"""
    ts = [t for t in (qbit_get("/api/v2/torrents/info", {"tag": PRIO_TAG}) or []) if t.get("progress", 0) < 1]
    over = len(ts) + adding - PRIO_MAX
    if over > 0:
        ts.sort(key=lambda t: (AUTO_TAG not in _tags(t), t.get("num_seeds", 0), t.get("dlspeed", 0)))
        _unstar(ts[:over], "making room for a new Get")


def prio_check(adding):          # kept for callers: never refuses any more, it makes room
    prio_make_room(adding)


def prio_apply():
    if not S.QBIT:
        return
    with _prio_lock:
        ts = qbit_get("/api/v2/torrents/info") or []
        now = time.time()
        prio, done_prio, throttle, unthrottle = [], [], [], []
        for t in ts:
            if PRIO_TAG in _tags(t):
                if t.get("progress", 0) >= 1:
                    done_prio.append(t)
                elif t.get("state") not in _IDLE:     # a paused priority torrent keeps its star but frees the line
                    prio.append(t)
        # dead swarm: starred, no seeders, no speed for 30 min -> un-star, cool down
        dead = []
        for t in prio:
            if t.get("num_seeds", 0) == 0 and t.get("dlspeed", 0) < 1024 and t.get("state") != "metaDL" or \
               t.get("state") == "metaDL" and t.get("num_seeds", 0) == 0 and t.get("num_leechs", 0) == 0:
                _stall.setdefault(t["hash"], now)
                if now - _stall[t["hash"]] > STALL_S:
                    dead.append(t)
            else:
                _stall.pop(t["hash"], None)
        if dead:
            _unstar(dead, "no seeders for 30 min")
            for t in dead: _cool[t["hash"]] = now; _stall.pop(t["hash"], None)
            prio = [t for t in prio if t not in dead]
        # fill the line: the unfinished torrents with the most connected seeders
        if len(prio) < PRIO_MAX:
            cand = [t for t in ts if t.get("progress", 0) < 1 and PRIO_TAG not in _tags(t) and t.get("state") not in _IDLE
                    and now - _cool.get(t["hash"], 0) > COOL_S and (t.get("num_seeds", 0) > 0 or t.get("num_complete", 0) > 0)]
            cand.sort(key=lambda t: (t.get("num_seeds", 0), t.get("num_complete", 0), t.get("dlspeed", 0)), reverse=True)
            pick = cand[:PRIO_MAX - len(prio)]
            if pick:
                h = "|".join(t["hash"] for t in pick)
                _qpost("/api/v2/torrents/addTags", {"hashes": h, "tags": f"{PRIO_TAG},{AUTO_TAG}"})
                print("priority: auto-starred " + ", ".join(f"{t.get('name', '')[:40]} ({t.get('num_seeds', 0)} seeds)" for t in pick), flush=True)
                for t in pick: t["tags"] = (t.get("tags") or "") + f",{PRIO_TAG},{AUTO_TAG}"
                prio += pick
        for t in ts:
            tg = _tags(t)
            if PRIO_TAG in tg and t.get("progress", 0) < 1:
                continue
            if prio and t.get("progress", 0) < 1:
                if THR_TAG not in tg or t.get("dl_limit", 0) != THROTTLE or t.get("up_limit", 0) > 0:
                    throttle.append(t)
            elif THR_TAG in tg:
                unthrottle.append(t)
        if done_prio:   # finished: back to a normal torrent (seeding, no force-start)
            h = "|".join(t["hash"] for t in done_prio)
            _qpost("/api/v2/torrents/setForceStart", {"hashes": h, "value": "false"})
            _qpost("/api/v2/torrents/removeTags", {"hashes": h, "tags": f"{PRIO_TAG},{AUTO_TAG}"})
        if prio:
            h = "|".join(t["hash"] for t in prio)
            if any(t.get("dl_limit", 0) > 0 or t.get("up_limit", 0) > 0 or not t.get("force_start") or THR_TAG in _tags(t) for t in prio):
                _qpost("/api/v2/torrents/setDownloadLimit", {"hashes": h, "limit": "0"})
                _qpost("/api/v2/torrents/setUploadLimit", {"hashes": h, "limit": "0"})
                _qpost("/api/v2/torrents/setForceStart", {"hashes": h, "value": "true"})
                _qpost("/api/v2/torrents/removeTags", {"hashes": h, "tags": THR_TAG})
                _qpost("/api/v2/torrents/topPrio", {"hashes": h})
        if throttle:
            h = "|".join(t["hash"] for t in throttle)
            _qpost("/api/v2/torrents/addTags", {"hashes": h, "tags": THR_TAG})
            _qpost("/api/v2/torrents/setDownloadLimit", {"hashes": h, "limit": str(THROTTLE)})
            _qpost("/api/v2/torrents/setUploadLimit", {"hashes": h, "limit": "0"})
        if unthrottle:
            h = "|".join(t["hash"] for t in unthrottle)
            _qpost("/api/v2/torrents/setDownloadLimit", {"hashes": h, "limit": "0"})
            _qpost("/api/v2/torrents/setUploadLimit", {"hashes": h, "limit": "0"})
            _qpost("/api/v2/torrents/removeTags", {"hashes": h, "tags": THR_TAG})


def _prio_soon():
    for wait in (1, 3, 6):          # a freshly added torrent shows up in qBit after a moment
        time.sleep(wait)
        try:
            prio_apply()
        except Exception as e:
            print("prio_apply:", e, flush=True)


def prio_loop():
    if not S.QBIT:
        return                      # no qBittorrent configured
    while True:
        try:
            prio_apply()
        except Exception as e:
            print("prio_apply:", e, flush=True)
        time.sleep(10)


def _prune_loop():
    while True:
        time.sleep(600)
        now = time.time()
        for k in [k for k, v in list(JOBS.items()) if now - v["created"] > 2 * 3600]:
            JOBS.pop(k, None)
        for k in [k for k, v in list(S.JOBS.items()) if now - v["created"] > 2 * 3600]:
            S.JOBS.pop(k, None)
        with LINK_LOCK:
            for k in [k for k, v in list(LINKS.items()) if now - v.get("t", now) > 6 * 3600]:
                LINKS.pop(k, None)


_dl_cache = {"t": 0, "v": None, "lock": threading.Lock()}


def downloads(fresh=False):
    """Cached for 2 s: every open Downloads page polls this."""
    with _dl_cache["lock"]:
        if not fresh and _dl_cache["v"] is not None and time.time() - _dl_cache["t"] < 2:
            return _dl_cache["v"]
        v = _downloads()
        _dl_cache.update(t=time.time(), v=v)
        return v


_RATE = {}


def _slsk_rate(user, d, done, state, avg):
    """smoothed transfer rate of one Soulseek folder (bytes/s): EMA of the bytes actually received between polls,
    so the ETA follows the real current speed (slskd's averageSpeed is per file since its start). 2026-11-26"""
    k, now = (user, d), time.time()
    p = _RATE.get(k)
    rate = avg
    if p and now - p[0] >= 2 and done >= p[1]:
        inst = (done - p[1]) / (now - p[0])
        rate = inst if p[2] is None else 0.65 * p[2] + 0.35 * inst
    elif p:
        rate = p[2] if p[2] is not None else avg
    if state != "Downloading":
        _RATE.pop(k, None); return avg
    if not p or now - p[0] >= 2:
        _RATE[k] = (now, done, rate)
    return rate or avg


def _downloads():
    out = {"torrents": [], "slsk": [], "dc": [], "yt": [], "log": [], "errors": []}
    try:
        out["yt"] = ytsrc.downloads()
    except Exception as e:
        out["errors"].append(f"YouTube: {e}")
    if dcpp.ENABLED:
        out["dc"], err = dcpp.bundles()
        if err:
            out["errors"].append(err)
        wanted_dc = _load("intents.json", {})
        for x in out["dc"]:
            x["route"] = (wanted_dc.get(x["folder"]) or {}).get("cat") or detect_route(x["folder"] or "", "music")
    if S.QBIT:
        try:
            ts = qbit_get("/api/v2/torrents/info", {"sort": "added_on", "reverse": "true"}) or []
            for t in ts[:500]:
                out["torrents"].append({
                    "hash": t["hash"], "name": t["name"], "cat": t.get("category"), "progress": t.get("progress", 0),
                    "state": TSTATE.get(t.get("state"), t.get("state")), "raw": t.get("state"), "size": t.get("size", 0),
                    "dl": t.get("dlspeed", 0), "up": t.get("upspeed", 0), "eta": t.get("eta"), "seeds": t.get("num_seeds", 0),
                    "added": t.get("added_on"), "ours": (t.get("category") or "").startswith(("ss-", "smartsearch")),
                    "path": t.get("content_path") or t.get("save_path") or "", "done_on": t.get("completion_on") or 0,
                    "prio": PRIO_TAG in _tags(t) and t.get("progress", 0) < 1, "throttled": THR_TAG in _tags(t),
                    "route": torrent_route(t),
                    "reroutable": t.get("progress", 0) < 1 or (t.get("save_path") or "").rstrip("/").startswith(STAGING)})
        except Exception as e:
            out["errors"].append(f"qBittorrent: {e}")
    try:
        users = S.slskd.call("/api/v0/transfers/downloads", timeout=20) or []
        for u in users:
            for d in u.get("directories", []):
                fs = d.get("files", [])
                size = sum(f.get("size", 0) for f in fs)
                done = sum(f.get("bytesTransferred", 0) for f in fs)
                states = [f.get("state", "") for f in fs]
                ok = sum(1 for s in states if "Succeeded" in s)
                bad = sum(1 for s in states if any(x in s for x in ("Errored", "Rejected", "Cancelled", "TimedOut", "Failed")))
                active = sum(1 for s in states if "InProgress" in s)
                st = ("Done" if ok == len(fs) else "Failed" if bad and not active and ok + bad == len(fs)
                      else "Downloading" if active else "Queued" if any("Queued" in s or "Requested" in s or "Initializing" in s for s in states)
                      else "Partial" if ok + bad == len(fs) else "Waiting")
                spd = _slsk_rate(u.get("username"), d.get("directory"), done, st,
                                 sum(f.get("averageSpeed", 0) for f in fs if "InProgress" in f.get("state", "")))
                out["slsk"].append({
                    "user": u.get("username"), "dir": d.get("directory"), "folder": [p for p in (d.get("directory") or "").split("\\") if p][-1:] or [""],
                    "files": len(fs), "ok": ok, "bad": bad, "size": size, "progress": done / size if size else 0,
                    "speed": spd, "eta": int((size - done) / spd) if spd > 0 and st == "Downloading" and size > done else None,
                    "state": st, "ids": [f["id"] for f in fs if f.get("id")],
                    "started": max((f.get("requestedAt") or "" for f in fs), default="")})
        out["slsk"].sort(key=lambda x: x["started"], reverse=True)
        wanted = _load("intents.json", {})
        for x in out["slsk"]:
            ar = AUTORETRY.get(_ar_key(x["user"], x["dir"]))
            if ar:
                x["autoretry"] = {"n": ar["n"], "max": AR_MAX, "next": int(ar["next"])}
            x["folder"] = x["folder"][0]
            x["route"] = (wanted.get(x["folder"]) or {}).get("cat") or detect_route(x["folder"], "music")
            try:   # slskd: "2026-11-09T17:12:34.1234567" (UTC, 7 fraction digits)
                x["added"] = int(calendar.timegm(time.strptime(x["started"][:19], "%Y-%m-%dT%H:%M:%S"))) if x["started"] else 0
            except ValueError:
                x["added"] = 0
    except Exception as e:
        out["errors"].append(f"slskd: {e}")
    try:
        with open(ORG_LOG, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 120000))
            lines = f.read().decode("utf-8", "replace").splitlines()[1:]
        filed = {}
        for ln in lines[::-1]:
            m = re.match(r"(\S+ \S+?),\d+ (\w+)\s+(.*)", ln)
            if not m or m.group(2) not in ("MUSIC", "MOVIE", "TV", "REVIEW", "AUDIOBOOK", "BOOK", "FILED", "ERROR", "SUBS", "SYNC", "WAIT"):
                continue
            if len(out["log"]) < 40:
                out["log"].append({"t": m.group(1), "kind": m.group(2), "text": m.group(3)[:300]})
            fm = re.match(r"(.+?) -> (\S.*?)(?:\s{2}\[|$)", m.group(3))
            if fm and m.group(2) != "ERROR":
                filed.setdefault(_dlkey(fm.group(1)), {"kind": m.group(2), "dest": fm.group(2).strip(), "t": m.group(1)})
        # "where did it end up": match finished downloads against what the organizer filed
        for x in out["torrents"] + out["slsk"] + out["dc"]:
            f = filed.get(_dlkey(x.get("name") or x.get("folder") or ""))
            if f:
                x["filed"] = f
    except OSError:
        pass
    return out


def _dlkey(name):
    return re.sub(r"[^0-9a-z]+", " ", (name or "").lower()).strip()


def dlaction(b):
    if str(b.get("action", "")).startswith("dc_"):
        return dcpp.action(b)
    if str(b.get("action", "")).startswith("yt_"):
        return ytsrc.action(b)
    a = b.get("action")
    if a in ("prio_on", "prio_off"):
        hs = b.get("hashes") or []
        if not hs:
            raise ValueError("no torrent selected")
        if a == "prio_on":
            prio_make_room(len(hs))
            _qpost("/api/v2/torrents/addTags", {"hashes": "|".join(hs), "tags": PRIO_TAG})
            _qpost("/api/v2/torrents/removeTags", {"hashes": "|".join(hs), "tags": AUTO_TAG})   # your star: kept over automatic ones
        else:
            h = "|".join(hs)
            _qpost("/api/v2/torrents/removeTags", {"hashes": h, "tags": f"{PRIO_TAG},{AUTO_TAG}"})
            _qpost("/api/v2/torrents/setForceStart", {"hashes": h, "value": "false"})
            for x in hs: _cool[x] = time.time()      # you un-starred it: no automatic star for 2 h
        prio_apply()
        return {"ok": True}
    if a in ("pause", "resume", "remove", "remove_files"):
        h = "|".join(b.get("hashes") or [])
        if not h:
            raise ValueError("no torrent selected")
        if a == "remove" or a == "remove_files":
            S.qbit.call("/api/v2/torrents/delete", {"hashes": h, "deleteFiles": "true" if a == "remove_files" else "false"})
        else:
            for p in ({"pause": ["/api/v2/torrents/stop", "/api/v2/torrents/pause"],
                       "resume": ["/api/v2/torrents/start", "/api/v2/torrents/resume"]}[a]):
                try:
                    S.qbit.call(p, {"hashes": h})
                    break
                except urllib.error.HTTPError as e:
                    if e.code != 404:
                        raise
        return {"ok": True}
    if a == "clean_torrents":      # finished torrents the organizer already moved (qBit shows "missing files")
        ts = qbit_get("/api/v2/torrents/info") or []
        hs = [t["hash"] for t in ts if (t.get("category") or "").startswith(("ss-", "smartsearch"))
              and (t.get("state") == "missingFiles" or (t.get("progress", 0) >= 1 and t.get("state") in ("pausedUP", "stoppedUP")))]
        if hs:
            S.qbit.call("/api/v2/torrents/delete", {"hashes": "|".join(hs), "deleteFiles": "false"})
        return {"ok": True, "removed": len(hs)}
    if a == "cancel":
        user = b.get("user")
        with AR_LOCK:
            if AUTORETRY.pop(_ar_key(user, b.get("dir")), None):
                _save("autoretry.json", AUTORETRY)
        for fid in b.get("ids") or []:
            try:
                S.slskd.call(f"/api/v0/transfers/downloads/{urllib.parse.quote(user)}/{fid}?remove=true", "DELETE")
            except urllib.error.HTTPError as e:
                if e.code != 404:
                    raise
        return {"ok": True}
    if a == "clear_done":
        for what in ("completed", "errored"):
            try:
                S.slskd.call(f"/api/v0/transfers/downloads/all/{what}", "DELETE")
            except urllib.error.HTTPError:
                pass
        return {"ok": True}
    if a == "retry":              # requeue now, then keep retrying in the background until the folder completes
        n = _requeue_failed(b.get("user"), b.get("dir"))
        with AR_LOCK:
            AUTORETRY[_ar_key(b.get("user"), b.get("dir"))] = {"user": b.get("user"), "dir": b.get("dir"), "n": 1,
                                                              "next": time.time() + _ar_delay(1), "t0": time.time()}
            _save("autoretry.json", AUTORETRY)
        return {"ok": True, "retried": n, "auto": True}
    if a == "retry_stop":
        with AR_LOCK:
            AUTORETRY.pop(_ar_key(b.get("user"), b.get("dir")), None)
            _save("autoretry.json", AUTORETRY)
        return {"ok": True}
    raise ValueError("unknown action")


# ---------------------------------------------------------------- persistent Soulseek retry
# One click on "Retry failed" keeps requeueing that folder's failed files (peers often reject/time out
# a few times before a slot opens) with backoff, until every file succeeded, the folder is cancelled,
# AR_MAX attempts or AR_HOURS passed.
BAD_STATES = ("Errored", "Rejected", "Cancelled", "TimedOut", "Failed")
AR_MAX, AR_HOURS = 30, 12
AR_LOCK = threading.Lock()
AUTORETRY = {}


def _ar_key(user, d):
    return f"{user}\x00{d}"


def _ar_delay(n):          # 30 s, 1, 2, 4, 8 min, then every 15 min
    return min(30 * 2 ** (n - 1), 900)


def _slsk_dir(user, d, users=None):
    users = users if users is not None else (S.slskd.call("/api/v0/transfers/downloads", timeout=20) or [])
    u = next((x for x in users if x.get("username") == user), None)
    return [f for dd in (u or {}).get("directories", []) if dd.get("directory") == d for f in dd.get("files", [])]


def _requeue_failed(user, d, fs=None):
    fs = [f for f in (fs if fs is not None else _slsk_dir(user, d)) if any(x in f.get("state", "") for x in BAD_STATES)]
    for f in fs:
        try:
            S.slskd.call(f"/api/v0/transfers/downloads/{urllib.parse.quote(user)}/{f['id']}?remove=true", "DELETE")
        except Exception:
            pass
    if fs:
        S.slskd.call(f"/api/v0/transfers/downloads/{urllib.parse.quote(user)}", "POST",
                     [{"filename": f["filename"], "size": f["size"]} for f in fs], timeout=60)
    return len(fs)


def _autoretry_loop():
    AUTORETRY.update(_load("autoretry.json", {}))
    while True:
        time.sleep(15)
        try:
            with AR_LOCK:
                todo = [dict(v) for v in AUTORETRY.values()]
            if not todo:
                continue
            users = S.slskd.call("/api/v0/transfers/downloads", timeout=20) or []
            now = time.time()
            for e in todo:
                k = _ar_key(e["user"], e["dir"])
                fs = _slsk_dir(e["user"], e["dir"], users)
                bad = [f for f in fs if any(x in f.get("state", "") for x in BAD_STATES)]
                done = not fs or all("Succeeded" in f.get("state", "") for f in fs)
                if done or e["n"] >= AR_MAX or now - e["t0"] > AR_HOURS * 3600:
                    with AR_LOCK:
                        AUTORETRY.pop(k, None)
                        _save("autoretry.json", AUTORETRY)
                    print(f"autoretry {'done' if done else 'gave up'}: {e['user']} {e['dir']} after {e['n']} tries", flush=True)
                    continue
                if not bad or now < e["next"]:
                    continue      # still downloading / queued at the peer, or waiting out the backoff
                try:
                    n = _requeue_failed(e["user"], e["dir"], fs)
                    print(f"autoretry #{e['n'] + 1}: {e['user']} {e['dir']} ({n} files)", flush=True)
                except Exception as ex:
                    print("autoretry requeue failed", ex, flush=True)
                with AR_LOCK:
                    if k in AUTORETRY:
                        AUTORETRY[k]["n"] += 1
                        AUTORETRY[k]["next"] = time.time() + _ar_delay(AUTORETRY[k]["n"])
                        _save("autoretry.json", AUTORETRY)
        except Exception as ex:
            print("autoretry loop", ex, flush=True)


# ---------------------------------------------------------------- category tree
def cats_view():
    return {"cats": [{"key": k, "label": v["label"], "icon": v["icon"], "dest": v["dest"],
                      "subs": [{"label": l, "id": i} for l, i in v["subs"]], "leagues": v.get("leagues", [])} for k, v in CATS.items()],
            "indexers": _indexers["list"], "jackett": bool(S.JACKETT and S.JACKETT_KEY), "qbit": bool(S.QBIT), "organizer": ORGANIZER, "sorter": SPORTS_SORTER, "host": HOST_TOOLS,
            "youtube": bool(ytsrc.ENABLED)}


def warm_indexers():
    """Fill the indexer health list at startup (cheap: one empty query in a tiny category).
    Retries for ~10 min: after a server reboot Jackett usually comes up after us."""
    if not (S.JACKETT and S.JACKETT_KEY):
        return                      # torrents are optional: no Jackett configured
    attempt = 0
    while True:
        try:
            note_indexers(jackett("test", [8000], timeout=120))     # full list: picks up added/removed sites
            if attempt:
                print(f"indexer list ok after {attempt} retries", flush=True)
            attempt = 0
            time.sleep(1800)
        except Exception as e:
            attempt += 1
            print("indexer list failed", e, "- retrying", flush=True)
            time.sleep(min(30 * attempt, 600))


def _queue_view():
    """Tape Lab queue view + exists: is the album folder still in the library? (a renamed / deleted album leaves a stale entry)"""
    v = _load("tapelab-queue-view.json", {}) or {}
    for x in v.get("items") or []:
        n = os.path.basename(str(x.get("name") or ""))
        x["exists"] = bool(n) and os.path.isdir(os.path.join(os.environ.get("LIBRARY_DIR", "/media"), "music", n))
    return v


# ---------------------------------------------------------------- HTTP glue
def handle(h, method, path, qs, body):
    """Return (code, payload) or None if the path isn't ours."""
    p = path[len("/api/x/"):]
    try:
        if method == "GET":
            if p == "cats":
                return 200, cats_view()
            if p == "sportteams":
                return 200, {"teams": sport_teams(qs.get("league", ""))}
            if p.startswith("job/"):
                v = job_view(p[4:], qs.get("h"))
                return (200, v) if v else (404, {"error": "This search has expired — run it again."})
            if p == "browse":
                return 200, browse(qs.get("cat", "all"), qs.get("sub") or None, qs.get("tracker") or None, qs.get("q", "").strip())
            if p == "user":
                return 200, user_view(qs["u"])
            if p == "userdir":
                return 200, user_dir(qs["u"], qs["d"])
            if p == "downloads":
                return 200, downloads()
            if p == "history":
                return 200, _load("history.json", [])
            if p == "sync":
                st = _load("sync-status.json", {})
                st["pending"] = os.path.exists(os.path.join(DATA, "sync-request"))
                return 200, st
            if p == "sports":
                st = _load("sports-status.json", {})
                st["pending"] = os.path.exists(os.path.join(DATA, "sports-request"))
                return 200, st
            if p.startswith("wii/"):    # Wii games section (wii.py, 2026-11-29)
                return wii.handle_get(p[4:], qs)
            if p == "linkinfo":             # Amazon / eBay link -> exact item + search queries (2026-11-30)
                return shoplink.handle(qs, S)
            if p in ("report", "reports"):   # Tape Lab correction reports for Media Hub (report.py, 2026-11-30)
                return report.handle(p, qs)
            if p.startswith("ctl/"):     # control panel: buttons for every job (ctl.py, 2026-11-30)
                return ctl.handle_get(p[4:], qs)
            if p == "art":          # Progress page artwork (art.py, 2026-11-28)
                return art.handle(qs)
            if p.startswith("music/"):
                return music.handle(p[6:], qs)
            if p.startswith("films/"):
                return films.handle(p[6:], qs)
            if p.startswith("reel/"):
                return reel.handle_get(p[5:], qs)
            if p.startswith("japan/"):
                return japan.handle_get(p[6:], qs)
            if p == "wanted":
                return 200, wantmod.view()
            if p.startswith("tape/"):
                return cass.handle_get(p[5:], qs)
            if p == "procstatus":            # ETA: organizer (organize.py) + Tape Lab / Colab queue (proc-eta.py)
                org = _load("organizer-progress.json", {})
                if org.get("state") == "running" and time.time() - org.get("updated", 0) > 6 * 3600:
                    org["state"] = "stale"
                return 200, {"now": time.time(), "organizer": org, "tapelab": _load("tapelab-status.json", {}), "jobs": _load("jobs-status.json", {}),
                             "queue": _queue_view(), "watchers": _load("watchers-view.json", {}), "lyrics": _load("lyrics-view.json", {}),
                             "ctl": ctl.brief(), "wanted_video": [{k: w.get(k) for k in ("name", "state", "origin", "grabbed", "added", "last", "episode")}
                                              for w in list(wantmod.ITEMS) if str(w.get("origin") or "").startswith(("Plex watchlist", "TV follow"))]}
            if p == "library":
                ql = S.norm(qs.get("q", ""))
                return 200, [{k: v for k, v in x.items() if k in ("kind", "name", "path")} for x in library() if ql and ql in x["n"]][:50]
        else:
            if p == "search":
                q = (body.get("q") or "").strip()[:200]
                cat = body.get("cat") if body.get("cat") in CATS else "all"
                src = body.get("src") if body.get("src") in ("all", "torrent", "slsk", "dc", "yt") else "all"
                if not q and not body.get("vhs") and not isinstance(body.get("finder"), dict):
                    return 400, {"error": "empty"}
                imdb = None
                m = IMDB_RX.search(q)
                if m:
                    imdb = imdb_lookup(m.group(1))
                    if not imdb:
                        return 400, {"error": f"IMDb doesn't know {m.group(1)}"}
                    rest = IMDB_RX.sub(" ", re.sub(r"https?://\S+", " ", q))
                    rest = re.sub(r"\s+", " ", rest).strip()      # extra words typed next to the link, e.g. "s02" or "2160p"
                    tv = (imdb["type"] or "").startswith("tv") and imdb["type"] not in ("tvMovie", "tvSpecial")
                    q = " ".join(x for x in [imdb["title"], "" if tv else str(imdb["year"] or ""), rest] if x)
                    imdb = dict(imdb, rest=rest)      # copy: imdb_lookup's dict is the shared cache entry
                    if cat == "all":
                        cat = "tv" if tv else "movies"
                vhs = bool(body.get("vhs"))
                if VHS_WORDS.search(q) and re.search(r"vhs", q, re.I):      # "alien 1979 vhs rip" -> VHS mode for "alien 1979"
                    vhs = True
                if vhs:
                    q = re.sub(r"\s+", " ", VHS_WORDS.sub(" ", q)).strip()
                    if cat == "all":
                        cat = "movies"
                fd = body.get("finder") if isinstance(body.get("finder"), dict) else None
                if fd and fd.get("lg") in FINDER_TOKEN:
                    finder = {"lg": fd["lg"], "tm": str(fd.get("tm") or "")[:60].strip()}
                    if str(fd.get("wk") or "").isdigit() and 0 <= int(fd["wk"]) <= 25:
                        finder["wk"] = int(fd["wk"])
                    if re.fullmatch(r"20\d\d-\d\d-\d\d", str(fd.get("dt") or "")):
                        finder["dt"] = fd["dt"]
                    q = FINDER_TOKEN[finder["lg"]]
                    jid = new_job(q, "sports", "torrent", finder=finder, filt=lambda items, f=finder: finder_filter(items, f))
                    return 200, {"id": jid, "q": q, "cat": "sports", "vhs": False, "finder": finder}
                add_history(q, cat)
                return 200, {"id": new_job(q, cat, src, imdb, vhs=vhs, yt=bool(body.get("yt"))), "q": q, "cat": cat, "vhs": vhs}
            if p in ("ctl/upload", "ctl", "tlorder") and not HOST_TOOLS:
                return 409, {"error": "Host tools are off (set HOST_TOOLS=1 and run a host runner, see README)"}
            if p == "ctl/upload":   # Media Hub: picture for "Set cover"
                return ctl.upload(body)
            if p == "ctl":          # control panel button press (ctl.py -> your host runner)
                return ctl.post(body)
            if p == "tlorder":      # Progress page: Tape Lab queue order / pause / delete (art.py)
                return 200, art.tl_order(body)
            if p == "detail":
                return 200, detail(body)
            if p == "grab":
                return 200, grab(body)
            if p == "dlaction":
                _dl_cache["v"] = None
                return 200, dlaction(body)
            if p == "music/avail":
                return 200, music.avail(body)
            if p.startswith("reel/"):
                return reel.handle_post(p[5:], body)
            if p.startswith("japan/"):
                return japan.handle_post(p[6:], body)
            if p == "wanted":
                return 200, wantmod.action(body)
            if p.startswith("tape/"):
                return cass.handle_post(p[5:], body)
            if p == "sync":
                # an external organizer (ORGANIZER=1) watches this file and files finished downloads right away
                opts = {"subs": bool(body.get("subs")), "max": max(1, min(int(body.get("max") or 20), 100)), "t": time.time()}
                _save("sync-request", opts)
                try:                                    # finished torrents' qBit entries point at moved files
                    dlaction({"action": "clean_torrents"})
                except Exception:
                    pass
                return 200, {"ok": True}
            if p == "route":
                return 200, reroute(body)
            if p == "sports":
                # an external sports sorter (SPORTS_SORTER=1) watches this file
                _save("sports-request", {"t": time.time()})
                return 200, {"ok": True}
            if p == "history":
                if body.get("clear"):
                    _save("history.json", [])
                return 200, {"ok": True}
        return 404, {"error": "not found"}
    except (KeyError, ValueError) as e:
        return 400, {"error": str(e)}
    except urllib.error.HTTPError as e:
        return 502, {"error": f"upstream HTTP {e.code}"}
    except Exception as e:
        import traceback; traceback.print_exc()
        return 502, {"error": str(e)}


def bind(server_module):
    global S
    S = server_module
    music.bind(server_module, sys.modules[__name__])
    art.bind(server_module, sys.modules[__name__], music)
    films.bind(server_module, sys.modules[__name__])
    dcpp.bind(sys.modules[__name__])
    ytsrc.bind(sys.modules[__name__])
    reel.bind(server_module, sys.modules[__name__])
    japan.bind(server_module, sys.modules[__name__])
    wantmod.bind(server_module, sys.modules[__name__])
    cass.bind(server_module, sys.modules[__name__])
    ctl.bind(sys.modules[__name__])
    threading.Thread(target=warm_indexers, daemon=True).start()
    threading.Thread(target=prio_loop, daemon=True).start()
    threading.Thread(target=_prune_loop, daemon=True).start()
    threading.Thread(target=_autoretry_loop, daemon=True).start()
