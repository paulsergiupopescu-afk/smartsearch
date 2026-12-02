"""Reel-to-reel: what reel tape rips actually exist right now, and a watch list that grabs wanted reels.

2026-11-27. Where reel rips live (researched with Jackett/Soulseek/Archive.org sweeps):
  * RuTracker, by far: "[MB] … (Label catno, MB, R2R)" PCM rips and the "[Reel-To-Reel, 7½ ips] … DSD128" series.
  * a few Soulseek users ("(Tape 7.5ips) [DSD128]", "[Reel To Reel]", "R2R" folders).
  * other trackers rarely (Tape Project, master-tape copies).
Shelf  = background crawl of those (every 12 h, or on demand), parsed into albums with their copies.
Watch list = the general Wanted list (want.py) filtered to format "reel".
Routes (under /api/x/reel/, auth checked by server.py):
  GET  shelf                 albums + stats + crawl state
  POST refresh               start a crawl now
  GET  wanted                watch list
  POST wanted {action: add|remove|check|auto, id?, artist?, album?, auto?}
"""
import json, re, threading, time, uuid

S = None   # server module
E = None   # engine module

# ---------------------------------------------------------------- detection
# Works on raw titles/paths AND on server.norm()'d text (lowercase, punctuation -> spaces).
REEL_PAT = (r"(reel[\s_-]*to[\s_-]*reel|(?<![a-z0-9])r2r(?![a-z0-9])|(?<![a-z])open[\s_-]?reel|(?<![a-z])quad[\s_-]?reel"
            r"|(?<![a-z])reel[\s_-]*(?:rip|transfer|tape|master)s?(?![a-z])|(?:from|of|off)[\s_-]+(?:the[\s_-]+|a[\s_-]+)?reel(?![a-z])"
            r"|[\[(]\s*(?:mb|reel|r2r)\s*[\])]|,\s*mb\s*[,)]"
            r"|(?<![a-z0-9])(?:\d{1,2}(?:[.,]\d{1,2})?\s?[½¾⅞]?|[½¾⅞]|\d \d \d|\d{1,2} \d \d)\s?ips(?![a-z])"
            r"|tape[\s_-]?project|катушк|магнитн\w*\s+лент)")
REEL_RX = re.compile(REEL_PAT, re.I)
# album titles and scene tags that only look like reels
REEL_NOT = re.compile(r"(?i)real[\s_-]*to[\s_-]*reel|reel[\s_-]*(?:2|to)[\s_-]*real|reel big fish|reel torque|highlight reel|"
                      r"reel street|team[\s_-]*r2r|r2r[\s_-]*(?:custom|installer|keygen|vst|patch)|[-_]r2r\s*$|duct tape|"
                      r"black tape project|tape projects")


def is_reel(text):
    t = text or ""
    if not REEL_RX.search(t):
        return False
    stripped = REEL_NOT.sub(" ", t)
    return bool(REEL_RX.search(stripped))


# ---------------------------------------------------------------- parsing
GENRE_MAP = [  # canonical genre, words (RuTracker genre prefixes, folder names)
    ("Jazz", r"jazz|bop|swing|bossa|big ?band|dixieland|fusion|джаз"),
    ("Blues", r"blues"),
    ("Rock", r"rock|metal|prog|psychedel|punk|grunge|new wave|krautrock|рок"),
    ("Soul & Funk", r"soul|funk|r&b|rhythm|disco|motown"),
    ("Pop", r"pop|europop|chanson|schlager|эстрад"),
    ("Classical", r"classical|opera|baroque|symphon|orchestr(?!al pop)|chamber|romantic|piano concerto|klassik|классик"),
    ("Easy Listening", r"easy listening|lounge|exotica|mood|space age|beautiful music|instrumental"),
    ("Country & Folk", r"country|folk|bluegrass|americana|singer-songwriter"),
    ("Soundtrack", r"soundtrack|score|musical|stage"),
    ("Latin", r"latin|samba|mambo|cha[- ]cha|salsa|tango"),
    ("Electronic", r"electronic|synth|ambient|electro|techno|house"),
    ("Reggae", r"reggae|ska|dub"),
]
GENRE_RX = [(g, re.compile(r, re.I)) for g, r in GENRE_MAP]
FRAC = {"½": 0.5, "¾": 0.75, "⅞": 0.875}
DSD_RATE = {"2.8": "DSD64", "2.82": "DSD64", "5.6": "DSD128", "5.64": "DSD128", "11.2": "DSD256", "11.28": "DSD256", "22.5": "DSD512", "22.58": "DSD512"}
LABEL_RX = re.compile(r"(?i)\b(tape project|analogue productions|ultra ?analogue|horch house|fon[eè]|opus ?3|chasing the dragon|"
                      r"stockfisch|groove note|wilson audio|sheffield|ampex|bell ?& ?howell|columbia|capitol|barclay|reel deal|"
                      r"united stereo tapes|ust|mercury|riverside|verve|impulse|blue note|atlantic|warner|reprise|rca|decca|"
                      r"philips|london|motown|a&m|elektra|polydor|emi)\b")


def genres_of(text):
    out = []
    for g, rx in GENRE_RX:
        if rx.search(text or "") and g not in out:
            out.append(g)
    return out


def speed_of(text):
    m = re.search(r"(?i)(?<![\d.,/])(\d{1,2}(?:[.,]\d{1,3})?)?\s*(?:&|and|\+)?\s*([½¾⅞]|1/2|3/4|7/8)?\s?ips\b", text or "")
    if not m or not (m.group(1) or m.group(2)):
        return None
    v = float((m.group(1) or "0").replace(",", ".")) + FRAC.get({"1/2": "½", "3/4": "¾", "7/8": "⅞"}.get(m.group(2) or "", m.group(2) or ""), 0)
    if v in (7.0, 3.0, 1.0) and not m.group(2):
        return None
    return v if 1 <= v <= 30 else None


def speed_label(v):
    if not v:
        return None
    whole, frac = int(v), v - int(v)
    sym = {0.5: "½", 0.75: "¾", 0.875: "⅞"}.get(round(frac, 3), "" if not frac else f"{frac:.2f}"[1:])
    return f"{whole if whole else ''}{sym} ips"


def digital_of(text):
    t = text or ""
    m = re.search(r"(?i)\bdsd\s?(64|128|256|512)\b", t)
    if m:
        return "DSD" + m.group(1)
    m = re.search(r"(?i)1[- ]?bit\s*/\s*(\d{1,2}[.,]\d{1,2})\s*mhz", t)
    if m:
        return DSD_RATE.get(m.group(1).replace(",", "."), "DSD")
    m = re.search(r"(?<![\d.])(16|24|32)\s?(?:bit)?\s?[/-]\s?(44|48|88|96|176|192|352|384)(?:[.,]\d)?(?:\s?khz)?(?![\d])", t, re.I)
    if m:
        return f"{m.group(1)}/{m.group(2)}"
    if re.search(r"(?i)\b(dsf|dff|dsd)\b", t):
        return "DSD"
    return None


def codec_of(text, exts=()):
    for c, rx in (("FLAC", r"\bflac\b"), ("WavPack", r"\bwav ?pack\b|\bwv\b"), ("APE", r"\bape\b"), ("DSF", r"\bdsf\b"),
                  ("DFF", r"\bdff\b"), ("WAV", r"\bwav\b"), ("ALAC", r"\balac\b"), ("MP3", r"\bmp3\b")):
        if re.search(rx, text or "", re.I):
            return c
    for e in ("flac", "dsf", "dff", "wv", "wav", "ape", "aiff", "mp3"):
        if e in exts:
            return {"wv": "WavPack"}.get(e, e.upper())
    return None


def tracks_of(text):
    m = re.search(r"(?i)\b(2|4|two|four|half|quarter)[\s_-]?track\b", text or "")
    if not m:
        return None
    return {"two": "2", "half": "2", "four": "4", "quarter": "4"}.get(m.group(1).lower(), m.group(1)) + "-track"


def gen_of(text):
    m = re.search(r"(?i)\b(1st|2nd|3rd|first|second)[\s_-]?gen", text or "")
    if m:
        return {"first": "1st", "second": "2nd"}.get(m.group(1).lower(), m.group(1).lower()) + " gen"
    if re.search(r"(?i)cop(y|ies) of (the )?master|master[\s_-]?tape|studio master|master reel|production master", text or ""):
        return "master copy"
    return None


PAREN = re.compile(r"\s*[\(\[\{][^\)\]\}]*[\)\]\}]")


def _clean(s):
    s = re.sub(r"[_]+", " ", s or "")
    s = PAREN.sub("", s)
    s = re.sub(r"(?i)(?:[\s,-]+(?:19|20)[\dx]{2})?[\s,-]+(?:flac|mp3|wav|ape|alac|dsd\d*|dsf|dff|\d{3} ?kbps|lossless|"
               r"(?:16|24|32)[ -]?bit)\b.*$", "", s)             # "IV FLAC", "Tapes - 19xx, FLAC", "… 1985-87, MP3, 320 kbps"
    s = re.sub(r"\s+[-–—]\s*$", "", s)
    return re.sub(r"\s+", " ", s).strip(" -–—.,")


def parse_torrent_title(title):
    """RuTracker style: '(Genre, Genre) [tag] [tag] Artist - Album (notes) - 1960, FLAC (tracks)(Re-release)'."""
    s = title.strip()
    genres_raw = ""
    m = re.match(r"^\(([^)]*)\)\s*", s)
    if m:
        genres_raw, s = m.group(1), s[m.end():]
    tags = []
    while True:
        m = re.match(r"^\[([^\]]*)\]\s*", s)
        if not m:
            break
        tags.append(m.group(1))
        s = s[m.end():]
    year = None
    codec_part = ""
    m = re.search(r"\s[-–—]\s*((?:19|20)\d\d)(?:\s*[/(][^,]*)?\s*,\s*(.+)$", s)
    if m:
        year, codec_part, s = int(m.group(1)), m.group(2), s[:m.start()]
    else:
        m = re.search(r"[\(\[]((?:19|20)\d\d)[\)\]]", s)
        year = int(m.group(1)) if m else None
    m0 = re.match(r"^\s*((?:19|20)\d\d)\s*[-–—.]\s*(?=.+\s[-–—]\s)", s)      # "1972 - Eric Clapton - At His Best"
    if m0:
        year, s = year or int(m0.group(1)), s[m0.end():]
    artist, album = "", s
    m = re.match(r"^(.+?)\s+[-–—]\s+(.+)$", s)
    if m:
        artist, album = m.group(1), m.group(2)
    m = re.search(r"\(((?:19|20)\d\d)\)\s*$", artist)
    if m:
        year = year or int(m.group(1))
    notes = [g.strip("()[]{} ") for g in re.findall(r"[\(\[\{][^\)\]\}]*[\)\]\}]", album)]
    return {"artist": _clean(artist), "album": _clean(album) or _clean(s), "year": year, "genres_raw": genres_raw,
            "tags": tags, "notes": notes, "codec_part": codec_part}


def parse_folder(path):
    parts = [p for p in re.split(r"[\\/]", path or "") if p and not p.startswith("@@")]
    leaf = parts[-1] if parts else ""
    if re.fullmatch(r"(?i)(cd|disc|disk|side|reel)\s*\w{0,3}|flac|dsd\w*|\d{2,3}[-_]?\d{0,3}", leaf) and len(parts) > 1:
        leaf = parts[-2]
        parts = parts[:-1]
    noise = (r"(?i)\d{4}([-.]\d\d){0,2}|music|musique|musik|share|shared|downloads?|complete|flac|mp3|lossless|audio\d?|hi-?res|[a-z#]|"
             r"\(\d+\)\s*\w|.*reel.*|r2r.*|albums?|discograph\w*|collections?|cassettes?|tapes?|tape rips?|cassette rips?|[a-z]\s*-\s*[a-z]|side\s*[ab12]")
    parent = next((p for p in reversed(parts[:-1]) if not re.fullmatch(noise, p)), "")
    year = None
    m = re.search(r"(?<!\d)((?:19|20)\d\d)(?!\d)", leaf)
    if m:
        year = int(m.group(1))
    body = re.sub(r"^\s*(?:19|20)\d\d\s*[-–.]\s*", "", leaf)
    artist, album = parent, body
    m = re.match(r"^(.+?)\s+[-–—]\s+(.+)$", body)
    if m:
        a, b = m.group(1), m.group(2)
        if re.fullmatch(r"\s*(?:19|20)\d\d\s*", a):
            album = b
        else:
            artist, album = a, b
            m2 = re.match(r"^\s*(?:19|20)\d\d\s*[-–.]\s*(.+)$", album)
            album = m2.group(1) if m2 else album
    if re.fullmatch(r"(?i)(music|musique|musik|share|shared|downloads?|complete|flac|mp3|audio\d?|hi-?res|reel.*|r2r.*|tapes?|jazz|rock|va|"
                    r"albums?|discograph\w*|collections?|cassettes?|tape rips?|cassette rips?|"
                    r"\d{4}([-.]\d\d){0,2}|\(\d+\)\s*\w)", artist or ""):
        artist = parent if artist != parent and not re.fullmatch(r"\d{4}([-.]\d\d){0,2}", parent or "") else ""
    notes = [g.strip("()[]{} ") for g in re.findall(r"[\(\[\{][^\)\]\}]*[\)\]\}]", leaf)]
    return {"artist": _clean(artist), "album": _clean(album), "year": year, "notes": notes,
            "genres_raw": " ".join(parts[:-1])}


def label_of(notes):
    for n in notes:
        if re.search(r"(?i)\b(r2r|mb|reel)\b", n) and re.search(r"[A-Za-z]{1,8}[\s-]?\d{3,}", n):      # "(Ampex Atlantic X 7200, US, MB, R2R)"
            bits = [b.strip() for b in n.split(",") if b.strip() and not re.fullmatch(r"(?i)mb|r2r|reel-?to-?reel|\d{1,2}[.,½]*\s?ips|\d+[-\s]?track", b.strip())]
            if bits:
                return ", ".join(bits)[:60]
    for n in notes:
        m = LABEL_RX.search(n)
        if m and not re.search(r"(?i)ips|dsd|\d+/\d+", n):
            return n[:60]
    return None


def title_is_reel(title):
    """is_reel(), minus albums that are merely CALLED "Reel to Reel" (Grand Puba, 1992 CD)."""
    if not is_reel(title):
        return False
    p = parse_torrent_title(title)
    if re.fullmatch(r"reel to reel", S.norm(p["album"])):
        rest = re.sub(r"(?i)reel[\s_-]*to[\s_-]*reel", " ", title, count=1)
        return is_reel(rest)
    return True


def copy_from_torrent(it, raw):
    p = parse_torrent_title(it["title"])
    text = it["title"]
    gr = genres_of(p["genres_raw"]) or genres_of(text)
    return {
        "src": "torrent", "where": it.get("tracker") or "Torrent", "raw": it["title"], "size": it.get("size") or 0,
        "seeders": it.get("seeders") or 0, "date": it.get("date"), "details": it.get("details"),
        "ref": it.get("ref"), "_link": raw.get("MagnetUri") or raw.get("Link"),
        "speed": speed_of(text), "tracks": tracks_of(text), "digital": digital_of(text), "codec": codec_of(p["codec_part"] or text),
        "gen": gen_of(text), "label": label_of(p["notes"] + p["tags"]),
        "artist": p["artist"], "album": p["album"], "year": p["year"] or it.get("year"), "genres": gr,
    }


def copy_from_slsk(g):
    p = parse_folder(g["dir"])
    text = g["dir"]
    exts = {f["filename"].rpartition(".")[2].lower() for f in g.get("_files") or []}
    bd = next((f for f in g.get("_files") or [] if (f.get("bitDepth") or 0) >= 16 and f.get("sampleRate")), None)
    dig = digital_of(text) or ("DSD" if exts & {"dsf", "dff"} else (f"{bd['bitDepth']}/{round(bd['sampleRate'] / 1000)}" if bd else None))
    return {
        "src": "slsk", "where": "Soulseek", "user": g["user"], "raw": [p for p in g["dir"].split("\\") if p][-1],
        "path": g["dir"], "size": g.get("size") or 0, "files": g.get("files") or 0, "slot": bool(g.get("slot")),
        "queue": g.get("queue") or 0, "ref": g.get("ref"), "mirrors": g.get("mirrors", 0),
        "speed": speed_of(text), "tracks": tracks_of(text), "digital": dig, "codec": codec_of(text, exts),
        "gen": gen_of(text), "label": label_of(p["notes"]),
        "artist": p["artist"], "album": p["album"], "year": p["year"] or g.get("year"), "genres": genres_of(text),
    }


AUDIO_EVID = re.compile(r"(?i)\b(flac|wav|ape|alac|wv|wavpack|dsd\d*|dsf|dff|lossless|(16|24|32)[ -]?bit|(16|24|32)\s?[/_-]\s?(44|48|88|96|176|192)|"
                        r"dvd-?a|bd-?lpcm|mp3|kbps)\b")


def keep_copy(c):
    """Shelf filter, also re-applied to saved shelves. Drops spoken-word archive reels (no audio format stated)
    and albums that are only CALLED "Reel to Reel"."""
    text = c.get("raw", "") if c["src"] == "torrent" else c.get("path", "")
    if c["src"] == "torrent" and not (c.get("where") or "").lower().startswith("rutracker") and not AUDIO_EVID.search(text):
        return False
    if re.fullmatch(r"reel to reel", S.norm(c.get("album") or "")):
        return is_reel(re.sub(r"(?i)reel[\s_-]*to[\s_-]*reel", " ", text, count=1))
    return True


def reparse(c):
    """Recompute the parsed fields of a saved copy (parser fixes apply without a 20-minute rescan)."""
    if c["src"] == "torrent":
        p = parse_torrent_title(c["raw"])
        c.update(artist=p["artist"], album=p["album"], year=p["year"] or c.get("year"), speed=speed_of(c["raw"]),
                 label=label_of(p["notes"] + p["tags"]), genres=genres_of(p["genres_raw"]) or genres_of(c["raw"]))
    else:
        p = parse_folder(c["path"])
        c.update(artist=p["artist"], album=p["album"], year=p["year"] or c.get("year"), speed=speed_of(c["path"]),
                 label=label_of(p["notes"]), genres=genres_of(c["path"]))
    return c


def lossless(c):
    return (c.get("codec") or "").upper() in ("FLAC", "WAVPACK", "APE", "DSF", "DFF", "WAV", "ALAC", "AIFF") or \
        bool(c.get("digital") and (c["digital"].startswith("DSD") or c["digital"].split("/")[0] in ("24", "32")))


# ---------------------------------------------------------------- shelf crawl
TOR_ALL = ["Reel-To-Reel", "R2R", "reel to reel transfer", "15 ips", "7.5 ips", "Tape Project", "quad reel", "R2R FLAC", "R2R DSD",
           "master tape copy reel"]
TOR_RT = (["Reel-To-Reel " + g for g in ("Jazz", "Rock", "Pop", "Blues", "Classical", "Soul", "Funk", "Country", "Folk", "Easy Listening",
                                         "Vocal", "Soundtrack", "Latin", "Disco", "Electronic", "Progressive", "Psychedelic", "Hard Rock",
                                         "Bossa Nova", "Orchestral", "Big Band", "Swing", "Lounge", "Exotica", "Opera")]
          + ["R2R " + g for g in ("Rock", "Jazz", "Pop", "Blues", "Classical", "Hard Rock", "Soul", "Progressive", "Psychedelic", "Folk")]
          + ["MB R2R", "R2R 24/96", "R2R 24/192", "R2R 32/96", "Reel-To-Reel DSD128", "Reel-To-Reel 24/96", "Reel-To-Reel 7½ ips",
             "Reel-To-Reel 3¾ ips", "Reel-To-Reel 15 ips", "Ampex R2R", "катушка"])
SLSK_Q = ["reel to reel flac", "reel to reel 24", "reel to reel dsd", "R2R flac", "R2R dsd", "R2R 24", "7.5ips", "15ips",
          "tape project", "reel jazz", "quad reel", "reel transfer", "reel rip"]
SHELF_TTL = 12 * 3600
SHELF = {"t": 0, "building": False, "stage": "", "albums": [], "errors": []}
SH_LOCK = threading.Lock()


def _ukey(s):
    """Like server.norm but keeps every script (server.norm drops Cyrillic/CJK, which merged unrelated albums)."""
    import unicodedata
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(ch for ch in s if not unicodedata.combining(ch)).lower()
    return re.sub(r"[\W_]+", " ", s).strip()


def akey(artist, album):
    return _ukey(artist) + "|" + _ukey(re.sub(r"(?i)\b(remaster(ed)?|stereo|mono|deluxe|edition|vol(ume)?\.?)\b", " ", album or ""))


def _torrent_copies(q, trackers=None):
    try:
        res, _ = E.fan_out(q, [3000], trackers, deadline=35)
    except Exception as e:
        SHELF["errors"].append(f"{q}: {e}"[:160])
        return []
    out = []
    for r in res:
        t = r.get("Title") or ""
        if not title_is_reel(t) or r.get("TrackerId") in E.PRIVATE_IX:
            continue
        it = E.torrent_item(r)
        if it["cat"] not in ("music", "other") or re.search(r"(?i)\b(audiobook|m4b|unabridged|epub|pdf|x264|1080p|720p|dvdrip)\b", t):
            continue
        c = copy_from_torrent(it, r)
        if keep_copy(c):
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
        if g["locked"] or g["files"] < 3 or not is_reel(g["dir"]):
            continue
        exts = {f["filename"].rpartition(".")[2].lower() for f in g.get("_files") or []}
        if not exts & S.LOSSLESS:
            continue
        c = copy_from_slsk(g)
        if c["album"] and keep_copy(c):
            out.append(c)
    return out


def group_albums(copies):
    albums = {}
    seen = set()
    for c in copies:
        sig = (c["src"], c.get("_link") or c.get("ref"))
        if sig in seen:
            continue
        seen.add(sig)
        if not c.get("album"):
            continue
        k = akey(c["artist"], c["album"])
        a = albums.get(k)
        if not a:
            a = albums[k] = {"key": k, "artist": c["artist"] or "Unknown artist", "album": c["album"], "year": c.get("year"),
                             "genres": [], "copies": []}
        a["copies"].append(c)
        a["year"] = a["year"] or c.get("year")
        for g in c.get("genres") or []:
            if g not in a["genres"]:
                a["genres"].append(g)
        if (not a["artist"] or a["artist"] == "Unknown artist") and c["artist"]:
            a["artist"] = c["artist"]
    out = []
    for a in albums.values():
        cs = a["copies"]
        cs.sort(key=lambda c: (-int(lossless(c)), -(c.get("seeders") or (5 if c.get("slot") else 1))))
        a["speeds"] = sorted({c["speed"] for c in cs if c.get("speed")})
        a["digital"] = sorted({c["digital"] for c in cs if c.get("digital")})
        a["sources"] = sorted({"RuTracker" if (c.get("where") or "").lower().startswith("rutracker") else
                               "Soulseek" if c["src"] == "slsk" else "Other trackers" for c in cs})
        a["seeders"] = max([c.get("seeders") or 0 for c in cs] or [0])
        a["newest"] = max([c.get("date") or "" for c in cs] or [""])
        a["lossless"] = any(lossless(c) for c in cs)
        a["genre"] = a["genres"][0] if a["genres"] else "Other"
        out.append(a)
    return out


def mark_library(albums):
    for a in albums:
        hit = None
        try:
            hit = E.in_library(f"{a['artist']} {a['album']}", a.get("year"), "music")
        except Exception:
            pass
        a["have"] = None
        if hit:
            a["have"] = {"name": hit["name"], "reel": bool(is_reel(hit["name"]) or re.search(r"(?i)reel", hit["name"]))}


def build_shelf():
    with SH_LOCK:
        if SHELF["building"]:
            return False
        SHELF["building"] = True
        SHELF["errors"] = []
    try:
        from concurrent.futures import ThreadPoolExecutor
        copies = []
        tsteps = [(q, None) for q in TOR_ALL] + [(q, ["rutracker"]) for q in TOR_RT]
        done = [0]
        total = len(tsteps) + len(SLSK_Q)

        def one(st):
            r = _torrent_copies(*st)
            done[0] += 1
            SHELF["stage"] = f"torrent sites: {done[0]}/{len(tsteps)} searches done"
            return r
        with ThreadPoolExecutor(4) as ex:          # 4 searches at a time: each one fans out to every indexer
            for r in ex.map(one, tsteps):
                copies += r
        for i, q in enumerate(SLSK_Q):
            SHELF["stage"] = f"Soulseek: “{q}” ({len(tsteps) + i + 1}/{total})"
            copies += _slsk_copies(q)
            time.sleep(2)
        albums = group_albums(copies)
        mark_library(albums)
        with SH_LOCK:
            SHELF.update(t=time.time(), albums=albums, stage="")
        E._save("reel-shelf.json", {"t": SHELF["t"], "albums": albums})
        print(f"reel shelf: {len(albums)} albums from {len(copies)} copies", flush=True)
        return True
    finally:
        SHELF["building"] = False
        SHELF["stage"] = ""


def _strip(c):
    return {k: v for k, v in c.items() if not k.startswith("_")}


def stats(albums):
    def count(fn):
        d = {}
        for a in albums:
            for v in fn(a):
                d[v] = d.get(v, 0) + 1
        return sorted(d.items(), key=lambda kv: -kv[1])
    return {
        "albums": len(albums), "copies": sum(len(a["copies"]) for a in albums),
        "lossless": sum(1 for a in albums if a["lossless"]),
        "have": sum(1 for a in albums if a.get("have")),
        "speed": count(lambda a: [speed_label(s) for s in a["speeds"]] or ["unknown"]),
        "genre": count(lambda a: [a["genre"]]),
        "digital": count(lambda a: sorted({"DSD" if d.startswith("DSD") else "24-bit PCM" if d.split("/")[0] in ("24", "32")
                                           else "16-bit PCM" for d in a["digital"]}) or ["not stated"]),
        "source": count(lambda a: a["sources"]),
        "decade": count(lambda a: [f"{a['year'] // 10 * 10}s"] if a.get("year") else ["unknown"]),
    }


def shelf_view():
    albums = SHELF["albums"]
    if albums and not albums[0].get("_lib_t") == E._lib["t"]:
        mark_library(albums)
        for a in albums:
            a["_lib_t"] = E._lib["t"]
    view = []
    for a in albums:
        b = {k: v for k, v in a.items() if not k.startswith("_") and k != "copies"}
        b["copies"] = [_strip(c) for c in a["copies"]]
        b["speedLabels"] = [speed_label(s) for s in a["speeds"]]
        view.append(b)
    return {"t": SHELF["t"], "building": SHELF["building"], "stage": SHELF["stage"], "errors": SHELF["errors"][-5:],
            "albums": view, "stats": stats(albums), "wanted": wanted_view()}


def _load_shelf():
    d = E._load("reel-shelf.json", {})
    albums = d.get("albums") or []
    copies = [reparse(c) for a in albums for c in a["copies"]]
    albums = group_albums([c for c in copies if keep_copy(c)])
    for a in albums:          # links live only in server memory: hand out fresh tokens for the saved ones
        for c in a["copies"]:
            if c["src"] == "torrent" and c.get("_link"):
                c["ref"] = "t:" + E.link_token(c["_link"])
    SHELF.update(t=d.get("t", 0), albums=albums)


def shelf_loop():
    _load_shelf()
    time.sleep(90)
    while True:
        try:
            if time.time() - SHELF["t"] > SHELF_TTL:
                build_shelf()
        except Exception as e:
            import traceback; traceback.print_exc()
            print("reel shelf crawl failed", e, flush=True)
        time.sleep(600)


# ---------------------------------------------------------------- watch list = the general Wanted list (want.py), reel format
def wanted_view():
    import want
    return want.view("reel")["items"]


def mark(title):
    """Remember a reel grab: the organizer converts reel DSD to FLAC 24/176.4
    and labels the album Reel, even when the torrent's folder name doesn't say "reel"."""
    if not title:
        return
    d = [x for x in E._load("reel-grabs.json", []) if x.get("t", 0) > time.time() - 60 * 86400]
    d.append({"title": title, "t": int(time.time())})
    E._save("reel-grabs.json", d[-500:])


# ---------------------------------------------------------------- routes
def handle_get(sub, qs):
    if sub == "shelf":
        return 200, shelf_view()
    if sub == "wanted":
        return 200, wanted_view()
    return 404, {"error": "not found"}


def handle_post(sub, body):
    if sub == "refresh":
        if SHELF["building"]:
            return 200, {"ok": True, "already": True}
        threading.Thread(target=build_shelf, daemon=True).start()
        return 200, {"ok": True}
    if sub == "wanted":
        import want
        if body.get("action") == "add":
            body = dict(body, fmt="reel", cat="music")
        return 200, want.action(body)
    return 404, {"error": "not found"}


def bind(server_module, engine_module):
    global S, E
    S, E = server_module, engine_module
    threading.Thread(target=shelf_loop, daemon=True).start()
