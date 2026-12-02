#!/usr/bin/env python3
"""slskd Smart Search — understands "madona cassete" or "9 25157-4", fans out
several Soulseek searches through slskd, then ranks whole folders (releases).

Stdlib only. Configuration is read from environment variables, see .env.example and README.md.
"""
import hashlib, hmac, json, os, re, secrets, threading, time, unicodedata, uuid
import collections
import urllib.parse, urllib.request, urllib.error
from difflib import SequenceMatcher
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from concurrent.futures import ThreadPoolExecutor

SLSKD = os.environ.get("SLSKD_URL", "http://slskd:5030").rstrip("/")
S_USER = os.environ.get("SLSKD_USER", "")
S_PASS = os.environ.get("SLSKD_PASS", "")
PORT = int(os.environ.get("PORT", "5031"))
JACKETT = os.environ.get("JACKETT_URL", "").rstrip("/")
JACKETT_KEY = os.environ.get("JACKETT_KEY", "")
QBIT = os.environ.get("QBIT_URL", "").rstrip("/")
QBIT_USER = os.environ.get("QBIT_USER", "")
QBIT_PASS = os.environ.get("QBIT_PASS", "")
QBIT_CATEGORY = os.environ.get("QBIT_CATEGORY", "smartsearch")
SECRET = (os.environ.get("SECRET") or secrets.token_hex(32)).encode()
UA = "slskd-smartsearch/1.0 (self-hosted)"
DISCOGS_TOKEN = os.environ.get("DISCOGS_TOKEN", "")   # optional: covers + 60 req/min instead of 25
HERE = os.path.dirname(os.path.abspath(__file__))
COOKIE_SECURE = os.environ.get("COOKIE_SECURE", "").strip().lower() in ("1", "true", "yes", "on")   # set when served over HTTPS

AUDIO = {"mp3", "flac", "m4a", "ogg", "opus", "wav", "aiff", "aif", "ape", "wv", "alac", "aac", "wma", "dsf", "dff"}
LOSSLESS = {"flac", "wav", "aiff", "aif", "ape", "wv", "alac", "dsf", "dff"}
STOP = {"the", "a", "an", "of", "and", "&", "de", "la", "le", "el", "si", "in", "on", "to"}

# release formats: typed words (fuzzy-matched), soulseek terms to try, regex for paths
FORMATS = {
    "Cassette": {
        "words": ["cassette", "casette", "cassete", "cassett", "kassette", "caseta", "casete", "casetă", "tape", "tapes", "k7", "mc", "cass"],
        "terms": ["cassette", "tape"],
        "rx": r"\b(cassettes?|casettes?|cassete|kassetten?|casete|caseta|tapes?|tape ?rip|k7|mc|cass|audio ?cassette)\b",
        "discogs": "Cassette",
    },
    "Vinyl": {
        "words": ["vinyl", "vinil", "vynil", "lp", "lps", "12inch", "7inch", "vinyl rip", "needledrop"],
        "terms": ["vinyl"],
        "rx": r"\b(vinyl|vinil|vynil|lp|needle ?drop|vinyl ?rip|12 ?inch|7 ?inch)\b",
        "discogs": "Vinyl",
    },
    "CD": {
        "words": ["cd", "cdda", "compact disc"],
        "terms": ["cd"],
        "rx": r"\b(cd|cdda|compact disc|cd ?rip)\b",
        "discogs": "CD",
    },
}
SHORT_FORMAT = {"mc", "k7", "lp", "cd", "cass", "lps"}  # only honoured as the last word
QUALITY = {"flac": "lossless", "lossless": "lossless", "wav": "lossless", "alac": "lossless",
           "mp3": "mp3", "320": "320", "24bit": "hires", "hires": "hires", "hi-res": "hires"}


def norm(s):
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def alnum(s):
    return norm(s).replace(" ", "")


def ratio(a, b):
    return SequenceMatcher(None, a, b).ratio()


# ---------------------------------------------------------------- HTTP helpers
def http_json(url, method="GET", body=None, headers=None, timeout=20):
    h = {"User-Agent": UA, "Accept": "application/json"}
    if headers:
        h.update(headers)
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
        return json.loads(raw) if raw.strip() else None


class Slskd:
    def __init__(self):
        self.token = None
        self.lock = threading.Lock()

    def login(self, user, pw):
        return http_json(SLSKD + "/api/v0/session", "POST", {"username": user, "password": pw})["token"]

    def call(self, path, method="GET", body=None, timeout=30):
        for attempt in (0, 1):
            with self.lock:
                if not self.token:
                    self.token = self.login(S_USER, S_PASS)
                tok = self.token
            try:
                return http_json(SLSKD + path, method, body, {"Authorization": "Bearer " + tok}, timeout)
            except urllib.error.HTTPError as e:
                if e.code == 401 and attempt == 0:
                    with self.lock:
                        self.token = None
                    continue
                raise


slskd = Slskd()


class RateLimited:
    """MusicBrainz wants <=1 req/s; Discogs unauthenticated ~25/min."""
    def __init__(self, gap):
        self.gap, self.last, self.lock = gap, 0.0, threading.Lock()

    def get(self, url):
        with self.lock:
            wait = self.last + self.gap - time.time()
            if wait > 0:
                time.sleep(wait)
            self.last = time.time()
        hdr = {"Authorization": f"Discogs token={DISCOGS_TOKEN}"} if DISCOGS_TOKEN and "api.discogs.com" in url else None
        for attempt in range(3):
            try:
                return http_json(url, timeout=12, headers=hdr)
            except urllib.error.HTTPError as e:
                if e.code in (429, 503) and attempt < 2:
                    time.sleep(1.5 * (attempt + 1) if e.code == 503 else 8 * (attempt + 1))
                    with self.lock:
                        self.last = time.time()
                    continue
                print("lookup failed", url, e, flush=True)
                return None
            except Exception as e:
                print("lookup failed", url, e, flush=True)
                return None


mb = RateLimited(1.05)
discogs = RateLimited(1.0 if DISCOGS_TOKEN else 2.0)   # unauthenticated Discogs allows ~25 req/min
CACHE_FILE = os.path.join(os.environ.get("DATA_DIR", "/data"), "lookup-cache.json")
_cache, _cache_lock, _cache_dirty = {}, threading.Lock(), [False]
try:
    with open(CACHE_FILE) as _f:
        _cache = {k: tuple(v) for k, v in json.load(_f).items() if v[0] > time.time()}
except (OSError, ValueError):
    pass


def _cache_saver():
    while True:
        time.sleep(30)
        if not _cache_dirty[0]:
            continue
        with _cache_lock:
            snap, _cache_dirty[0] = dict(_cache), False
        try:
            with open(CACHE_FILE + ".tmp", "w") as f:
                json.dump(snap, f)
            os.replace(CACHE_FILE + ".tmp", CACHE_FILE)
        except OSError as e:
            print("cache save failed", e, flush=True)


threading.Thread(target=_cache_saver, daemon=True).start()


def cached(key, fn):
    hit = _cache.get(key)
    if hit and hit[0] > time.time():
        return hit[1]
    val = fn()
    if val is not None:
        with _cache_lock:
            _cache[key] = (time.time() + 7 * 86400, val)
            if len(_cache) > 4000:      # drop the entries closest to expiry
                for k, _ in sorted(_cache.items(), key=lambda kv: kv[1][0])[:1000]:
                    _cache.pop(k, None)
            _cache_dirty[0] = True
    return val


def dq(params):
    return cached("dq" + json.dumps(params, sort_keys=True),
                  lambda: discogs.get("https://api.discogs.com/database/search?" + urllib.parse.urlencode(params)))


def discogs_release(rid):
    return cached(f"dr{rid}", lambda: discogs.get(f"https://api.discogs.com/releases/{rid}"))


def clean_artist(name):
    """Discogs names: 'Goff (2), The' -> 'The Goff', 'Prince (3)' -> 'Prince', 'Sade*' -> 'Sade'."""
    n = re.sub(r"\s*\(\d+\)", "", name or "").replace("*", "").strip()
    m = re.fullmatch(r"(.+?),\s*(The|A|An|Die|Les|La|Le|Los|El)", n)
    return f"{m.group(2)} {m.group(1)}" if m else n


# ---------------------------------------------------------------- query understanding
CATNO_TOKEN = re.compile(r"\d")


def find_catno(raw):
    """Return the most catalog-number-looking span, e.g. '9 25157-4', 'PKF-1031', 'SRCS 1234'."""
    toks = raw.split()
    best, i = None, 0
    while i < len(toks):
        if sum(c.isdigit() for c in toks[i]) >= 1 and (sum(c.isdigit() for c in toks[i]) >= 3 or "-" in toks[i]):
            j = i
            # extend left over a short prefix like "SIRE", "PKF", "9", "WX"
            if j > 0 and (re.fullmatch(r"[A-Za-z]{1,5}|\d{1,2}", toks[j - 1]) and (toks[j - 1].isupper() or toks[j - 1].isdigit())):
                j -= 1
            k = i + 1
            while k < len(toks) and re.fullmatch(r"[\dA-Za-z]{0,3}\d[\dA-Za-z-]*|-?\d{1,2}|[A-Z]", toks[k]):
                k += 1
            span = " ".join(toks[j:k])
            digits = sum(c.isdigit() for c in span)
            if re.fullmatch(r"(19|20)\d\d", span):  # a year, not a catno
                i += 1
                continue
            if digits >= 3 and (best is None or digits > sum(c.isdigit() for c in best)):
                best = span
            i = k
        else:
            i += 1
    return best


COUNTRIES = {
    "US": ["us", "usa", "u s", "u s a", "america", "american", "united states", "states"],
    "UK": ["uk", "u k", "british", "britain", "england", "english", "united kingdom", "gb"],
    "Europe": ["europe", "european", "eu"],
    "Germany": ["germany", "german", "deutschland", "west germany", "de"],
    "Japan": ["japan", "japanese", "jp", "jpn"],
    "France": ["france", "french"], "Italy": ["italy", "italian"], "Canada": ["canada", "canadian"],
    "Australia": ["australia", "australian", "aus"], "Netherlands": ["netherlands", "dutch", "holland"],
    "Spain": ["spain", "spanish"], "Poland": ["poland", "polish"], "Romania": ["romania", "romanian", "ro"],
    "Russia": ["russia", "russian"], "USSR": ["ussr", "soviet"], "Brazil": ["brazil", "brazilian"],
    "Mexico": ["mexico", "mexican"], "South Korea": ["korea", "korean", "south korea"], "Taiwan": ["taiwan"],
    "Indonesia": ["indonesia", "indonesian"], "Malaysia": ["malaysia"], "Thailand": ["thailand", "thai"],
    "Philippines": ["philippines", "filipino"], "India": ["india", "indian"], "Greece": ["greece", "greek"],
    "Yugoslavia": ["yugoslavia", "yugoslav"], "Czechoslovakia": ["czechoslovakia"], "Hungary": ["hungary", "hungarian"],
    "Bulgaria": ["bulgaria", "bulgarian"], "Turkey": ["turkey", "turkish"], "Argentina": ["argentina"],
    "Sweden": ["sweden", "swedish"], "Saudi Arabia": ["saudi"], "Israel": ["israel", "israeli"],
    "South Africa": ["south africa"], "Portugal": ["portugal", "portuguese"], "Singapore": ["singapore"],
}
ALIAS2COUNTRY = {a: c for c, al in COUNTRIES.items() for a in al}
ORIGINAL_WORDS = {"original", "orig", "og", "first", "1st", "earliest"}
NOISE_WORDS = {"press", "pressing", "pressed", "presses", "rip", "rips", "ripped", "transfer", "digitized", "copy",
               "version", "release", "edition", "album", "full", "complete", "download", "the original"}


def detect_modifiers(words):
    """Pull out country ('us', 'japanese'…), 'original/first pressing' and filler like 'rip'."""
    country, original, rest, notes = None, False, [], []
    i = 0
    while i < len(words):
        w2 = norm(" ".join(words[i:i + 2])) if i + 1 < len(words) else None
        w = norm(words[i])
        if w2 and w2 in ALIAS2COUNTRY and not country:
            country = ALIAS2COUNTRY[w2]; i += 2; continue
        if w in ALIAS2COUNTRY and not country and (len(w) > 2 or words[i].isupper() or w in ("us", "uk")):
            country = ALIAS2COUNTRY[w]; i += 1; continue
        if w in ORIGINAL_WORDS:
            original = True; i += 1; continue
        if w in NOISE_WORDS or w == "":
            i += 1; continue
        rest.append(words[i]); i += 1
    if country:
        notes.append(f"country: {country}")
    if original:
        notes.append("original (first) pressing")
    return country, original, rest, notes


def detect_format(words):
    fmt, quality, rest, notes = None, None, [], []
    for idx, w in enumerate(words):
        lw = w.lower()
        if lw in QUALITY:
            quality = QUALITY[lw]
            continue
        hit = None
        for name, f in FORMATS.items():
            for cand in f["words"]:
                if lw == cand:
                    if lw in SHORT_FORMAT and idx != len(words) - 1:
                        continue
                    hit = name
                elif len(lw) >= 5 and len(cand) >= 5 and ratio(lw, cand) >= 0.8:
                    hit = name
            if hit:
                break
        if hit and not fmt:
            fmt = hit
            if lw not in FORMATS[hit]["words"][:1]:
                notes.append(f"“{w}” → {hit.lower()}")
            continue
        rest.append(w)
    return fmt, quality, rest, notes


def resolve_artist(words):
    """Fuzzy-match the leading words against MusicBrainz artists. Returns (artist, nwords, score)."""
    if not words:
        return None
    text = " ".join(words[:6])
    q = " ".join(f"{norm(w)}~" for w in text.split() if norm(w))
    if not q:
        return None
    res = cached("mba" + q, lambda: mb.get("https://musicbrainz.org/ws/2/artist/?" + urllib.parse.urlencode(
        {"query": f"artist:({q})", "fmt": "json", "limit": 10})))
    best = None
    for a in (res or {}).get("artists", []):
        names = [a["name"]] + [al["name"] for al in a.get("aliases", []) if al.get("name")]
        for n in range(min(len(words), 6), 0, -1):
            prefix = norm(" ".join(words[:n]))
            for name in names:
                r = ratio(prefix, norm(name))
                if norm(name).startswith("the ") and not prefix.startswith("the "):
                    r = max(r, ratio(prefix, norm(name)[4:]))
                # prefer popular / high-score MB hits, and longer prefixes
                s = r * 100 + a.get("score", 0) * 0.1 + n * 2
                if r >= 0.8 and (best is None or s > best[2]):
                    best = (a["name"], n, s)
    return best


def pick_artist_split(words):
    """Try the artist at the start AND at the end ('nevermind nirvana'); keep the split Discogs confirms.
    Returns (artist, remaining_words) or None."""
    cands = []
    pre = resolve_artist(words) or resolve_artist_discogs(words)
    if pre:
        cands.append((pre[0], words[pre[1]:]))
    for n in range(min(3, len(words) - 1), 0, -1):
        a = resolve_artist(words[-n:])
        if a and a[1] == n:
            cands.append((a[0], words[:-n]))
            break
    if len(cands) >= 2:
        for name, rest in cands:
            if rest and (dq({"artist": name, "release_title": " ".join(rest), "type": "release", "per_page": 3}) or {}).get("results"):
                return name, rest
    return cands[0] if cands else None


def resolve_artist_discogs(words):
    best = None
    for n in range(min(len(words), 4), 0, -1):
        res = dq({"q": " ".join(words[:n]), "type": "artist", "per_page": 10})
        for h in (res or {}).get("results", []):
            name = clean_artist(h.get("title"))
            r = ratio(norm(" ".join(words[:n])), norm(name))
            if r >= 0.8 and (best is None or r + n * 0.05 > best[2]):
                best = (name, n, r + n * 0.05)
        if best:
            return best
    return None


def fuzzy_cover(a_words, b_words):
    """fraction of a_words that have a close match in b_words"""
    if not a_words:
        return 0
    return sum(1 for w in a_words if any(w == x or (len(w) > 3 and ratio(w, x) >= 0.85) for x in b_words)) / len(a_words)


def resolve_by_discogs_q(words):
    """'Nevermind nirvana' / 'nirvana nevermind' -> the master release, whatever the word order."""
    qw = [w for w in norm(" ".join(words)).split() if w not in STOP]
    if not qw:
        return None
    best = None
    for typ in ("master", "release"):
        res = dq({"q": " ".join(words), "type": typ, "per_page": 15})
        for h in (res or {}).get("results", []):
            a, _, t = (h.get("title") or "").partition(" - ")
            rw = [w for w in norm(clean_artist(a) + " " + t).split() if w not in STOP]
            rec, prec = fuzzy_cover(qw, rw), fuzzy_cover(rw, qw)
            if rec < 0.99 or prec < 0.7:
                continue
            c = (h.get("community") or {})
            sc = rec + prec + min(0.3, (c.get("have", 0) or 0) / 20000)
            if best is None or sc > best[0]:
                best = (sc, typ, h, clean_artist(a), t)
        if best:
            break
    return best


URL_DISCOGS = re.compile(r"discogs\.com/(?:[a-z]{2}(?:-[a-z]{2})?/)?(?:[^/?#]+/)?(release|master)/(\d+)", re.I)
URL_MB = re.compile(r"musicbrainz\.org/(release|release-group)/([0-9a-f-]{36})", re.I)


def resolve_url(raw):
    """A pasted Discogs/MusicBrainz link -> 'discogs:<release id>' or 'Artist Title'. None if not a link."""
    m = URL_DISCOGS.search(raw)
    if m:
        kind, rid = m.group(1).lower(), m.group(2)
        if kind == "release":
            return f"discogs:{rid}"
        ms = cached(f"dm{rid}", lambda: discogs.get(f"https://api.discogs.com/masters/{rid}"))
        if ms and ms.get("main_release"):
            return f"discogs:{ms['main_release']}"
        return None
    m = URL_MB.search(raw)
    if m:
        kind, mbid = m.group(1).lower(), m.group(2)
        d = cached(f"mbu{mbid}", lambda: mb.get(f"https://musicbrainz.org/ws/2/{kind}/{mbid}?inc=artist-credits&fmt=json"))
        if d:
            art = "".join(c.get("name", "") + c.get("joinphrase", "") for c in d.get("artist-credit", []))
            return f"{art} {d.get('title', '')}".strip()
    return None


def interpret(q, job):
    raw = q.strip()
    if re.search(r"https?://|www\.|\.com/", raw):
        job["stage"] = "Reading the link…"
        resolved = resolve_url(raw)
        if not resolved:
            raise ValueError("That link isn't a Discogs or MusicBrainz release/master page — paste one of those, or type artist and album.")
        raw = resolved
    it = {"raw": raw, "pinned": False, "pressings": [], "versions": [], "master_id": None, "year": None, "artist": None, "title": None, "catno": None, "format": None, "quality": None,
          "notes": [], "releases": [], "release": None, "tracks": [], "known_titles": [], "terms": []}

    m = re.fullmatch(r"discogs:(\d+)", raw)
    if m:
        rel = discogs_release(m.group(1))
        if rel:
            fill_from_release(it, rel)
            it["pinned"] = True
            it["notes"].append("exact pressing selected")
            load_pressings(it, job, pinned=True)
        return it

    catno = find_catno(raw)
    rest_raw = raw
    if catno:
        job["stage"] = f"Looking up catalog number {catno}…"
        res = dq({"catno": catno, "type": "release", "per_page": 50})
        hits = (res or {}).get("results", [])
        if not hits and re.search(r"[\s-]", catno):
            res = dq({"catno": re.sub(r"[\s-]+", "", catno), "type": "release", "per_page": 50})
            hits = (res or {}).get("results", [])
        if not hits:  # MusicBrainz as a fallback
            mbr = mb.get("https://musicbrainz.org/ws/2/release/?" + urllib.parse.urlencode(
                {"query": f'catno:"{catno}"', "fmt": "json", "limit": 10}))
            for r in (mbr or {}).get("releases", []):
                hits.append({"title": f'{r["artist-credit"][0]["name"]} - {r["title"]}', "catno": catno,
                             "format": [m.get("format", "") for m in r.get("media", [])], "year": (r.get("date") or "")[:4],
                             "country": r.get("country"), "id": None, "mbid": r["id"]})
        if hits:
            it["catno"] = catno
            rest_raw = raw.replace(catno, " ")
            # words typed next to the code ("simple minds SC 134") pick among releases sharing it
            fmt_words = {w for f in FORMATS.values() for w in f["words"]}
            extra = [w for w in norm(rest_raw).split() if w not in STOP and w not in fmt_words and w not in ALIAS2COUNTRY
                     and w not in ORIGINAL_WORDS and w not in NOISE_WORDS and not re.fullmatch(r"(19|20)\d\d", w)]
            if extra:
                def fit(h):
                    a_, _, t_ = (h.get("title") or "").partition(" - ")
                    aw, tw = norm(clean_artist(a_)).split(), norm(t_).split()
                    # artist words count double: "simple minds" must beat a title containing "mind"
                    return fuzzy_cover(extra, aw) * 2 + fuzzy_cover(extra, aw + tw)
                best_fit = max(fit(h) for h in hits)
                if best_fit >= 1.0:
                    hits = [h for h in hits if fit(h) >= best_fit - 0.01]
            groups = {}
            for h in hits:
                key = norm(h.get("title", ""))
                g = groups.setdefault(key, {"title": h.get("title"), "ids": [], "formats": set(), "years": set(), "countries": set(),
                                            "thumb": h.get("thumb")})
                g["ids"].append(h.get("id"))
                g["have"] = g.get("have", 0) + ((h.get("community") or {}).get("have") or 0)
                g.setdefault("first", h)
                g["formats"].update(x for x in h.get("format", []) if x)
                if h.get("year"): g["years"].add(str(h["year"]))
                if h.get("country"): g["countries"].add(h["country"])
            it["releases"] = [{"title": g["title"], "id": next((i for i in g["ids"] if i), None), "count": len(g["ids"]),
                               "formats": sorted(g["formats"])[:4], "years": sorted(g["years"])[:3],
                               "countries": sorted(g["countries"])[:4], "thumb": g["thumb"]}
                              for g in sorted(groups.values(), key=lambda g: (-g.get("have", 0), -len(g["ids"])))][:12]
            ranked = sorted(groups.values(), key=lambda g: -g.get("have", 0))
            if len(ranked) > 1 and not (ranked[0]["have"] >= 50 and ranked[0]["have"] >= 5 * max(1, ranked[1]["have"])):
                # the code is shared by unrelated releases: don't guess, let the user pick
                it["ambiguous"] = True
                it["notes"].append(f"“{catno}” is used by {len(groups)} different releases. Pick yours, or add the artist name")
                return it
            top = ranked[0]["first"]
            if top.get("id"):
                rel = discogs_release(top["id"])
                if rel:
                    fill_from_release(it, rel)
                    it["catno"] = catno
                    it["pinned"] = True
            if not it["artist"]:
                a, _, t = (top.get("title") or "").partition(" - ")
                it["artist"], it["title"] = clean_artist(a), t
            if not it["format"]:
                for name, f in FORMATS.items():
                    if f["discogs"] in (top.get("format") or []):
                        it["format"] = name
            if it.get("pinned"):
                load_pressings(it, job, pinned=True)
        else:
            it["notes"].append(f"“{catno}” not found in Discogs/MusicBrainz — searching it literally")

    words = rest_raw.split()
    years = [w for w in words if re.fullmatch(r"(19[4-9]\d|20[0-3]\d)", w)]
    if years and len(words) > 1:
        it["year"] = years[0]
        words = [w for w in words if w != years[0]]
    fmt, quality, words, notes = detect_format(words)
    it["notes"] += notes
    it["format"] = it["format"] or fmt
    it["quality"] = quality
    country, original, words, mnotes = detect_modifiers(words)
    it["country"], it["original"] = country, original
    it["notes"] += mnotes

    if not it["artist"] and len(words) >= 2:
        job["stage"] = "Recognising artist & album…"
        hit = resolve_by_discogs_q(words)
        if hit:
            _, typ, h, artist, title = hit
            if typ == "master":
                mres = cached(f"dm{h['id']}", lambda: discogs.get(f"https://api.discogs.com/masters/{h['id']}"))
                rel = discogs_release(mres["main_release"]) if mres and mres.get("main_release") else None
            else:
                rel = discogs_release(h["id"])
            if rel:
                keep_fmt = it["format"]
                fill_from_release(it, rel)
                it["format"], it["catno"] = keep_fmt, None
                it["artist"], it["title"] = artist or it["artist"], title or it["title"]
                if norm(" ".join(words[:len(artist.split())])) != norm(artist):
                    it["notes"].append(f"artist: {artist}, album: {title}")
                load_pressings(it, job, pinned=False)
                words = []

    if not it["artist"] and words:
        job["stage"] = "Recognising artist…"
        a = pick_artist_split(words)
        if a:
            name, rest = a
            typed = " ".join(w for w in words if w not in rest)
            if norm(typed) != norm(name):
                it["notes"].append(f"“{typed}” → {name}")
            it["artist"] = name
            words = rest
        if words:
            it["title"] = " ".join(words)
        if it["artist"] and it["title"]:
            job["stage"] = "Matching release…"
            params = {"artist": it["artist"], "release_title": it["title"], "type": "release", "per_page": 25}
            if it["format"]:
                params["format"] = FORMATS[it["format"]]["discogs"]
            if it["year"]:
                params["year"] = it["year"]
            res = dq(params)
            if not (res or {}).get("results") and it["year"]:
                params.pop("year"); res = dq(params)
            hits = (res or {}).get("results", [])
            if hits:
                it["releases"] = summarize_hits(hits)
                rel = discogs_release(hits[0]["id"])
                if rel:
                    keep_fmt, keep_title = it["format"], it["title"]
                    fill_from_release(it, rel)
                    # a guessed pressing must not force its format/catno on the search
                    it["format"], it["catno"] = keep_fmt, None
                    if ratio(norm(keep_title), norm(it["title"])) < 0.6:
                        it["title"] = keep_title
                    else:
                        load_pressings(it, job, pinned=False)
        elif it["artist"] and it["format"]:
            job["stage"] = f"Listing known {it['format'].lower()} releases…"
            base = {"artist": it["artist"], "format": FORMATS[it["format"]]["discogs"], "per_page": 50}
            if it["year"]:
                base["year"] = it["year"]
            res = dq(dict(base, type="master"))
            hits = (res or {}).get("results", []) or (dq(dict(base, type="release")) or {}).get("results", [])
            titles = []
            for h in hits:
                a, _, t = (h.get("title") or "").partition(" - ")
                if t and ratio(norm(clean_artist(a)), norm(it["artist"])) > 0.8 and norm(t) not in {norm(x) for x in titles}:
                    titles.append(t)
            it["known_titles"] = titles[:24]
    return it


def summarize_hits(hits):
    out, seen = [], set()
    for h in hits:
        key = (norm(h.get("title", "")), h.get("year"), tuple(h.get("format", [])[:1]))
        if key in seen:
            continue
        seen.add(key)
        out.append({"title": h.get("title"), "id": h.get("id"), "count": 1, "formats": h.get("format", [])[:4],
                    "years": [str(h["year"])] if h.get("year") else [], "countries": [h["country"]] if h.get("country") else [],
                    "catno": h.get("catno"), "thumb": h.get("thumb")})
    return out[:8]


def fill_from_release(it, rel):
    it["artist"] = clean_artist((rel.get("artists") or [{}])[0].get("name") or rel.get("artists_sort"))
    it["title"] = rel.get("title")
    labels = rel.get("labels") or []
    if labels and not it.get("catno") and norm(labels[0].get("catno")) not in ("none", "", "n a"):
        it["catno"] = labels[0].get("catno")
    fmts = [f.get("name") for f in rel.get("formats", [])]
    for name, f in FORMATS.items():
        if f["discogs"] in fmts:
            it["format"] = name
    it["release"] = {"id": rel.get("id"), "year": rel.get("year"), "country": rel.get("country"),
                     "label": labels[0].get("name") if labels else None,
                     "formats": ", ".join(filter(None, [f.get("name") for f in rel.get("formats", [])] +
                                                 sum([f.get("descriptions", []) for f in rel.get("formats", [])], []))),
                     "url": rel.get("uri"), "thumb": (rel.get("images") or [{}])[0].get("uri150") or rel.get("thumb")}
    it["tracks"] = [{"pos": t.get("position"), "title": t.get("title"), "dur": t.get("duration")}
                    for t in rel.get("tracklist", []) if t.get("type_", "track") == "track"]
    it["master_id"] = rel.get("master_id")
    it["pressings"] = [pressing_from_release(rel)]


def dur_s(d):
    m = re.fullmatch(r"(?:(\d+):)?(\d+):(\d\d)", (d or "").strip())
    if not m:
        return None
    h, mi, se = m.groups()
    return int(h or 0) * 3600 + int(mi) * 60 + int(se)


def pressing_from_release(rel):
    labels = rel.get("labels") or []
    catno = next((l.get("catno") for l in labels if norm(l.get("catno")) not in ("none", "", "n a")), None)
    descr = sum([f.get("descriptions", []) for f in rel.get("formats", [])], [])
    tracks = [{"pos": t.get("position") or "", "title": t.get("title") or "", "dur": dur_s(t.get("duration"))}
              for t in rel.get("tracklist", []) if t.get("type_", "track") == "track" and t.get("title")]
    catnos = [l.get("catno") for l in labels if norm(l.get("catno")) not in ("none", "", "n a")]
    for ident in rel.get("identifiers", []):  # matrix/other catalog codes sometimes used in rip names
        if ident.get("type") in ("Label Code",) and ident.get("value"):
            catnos.append(ident["value"])
    return {"id": rel.get("id"), "country": rel.get("country"), "year": rel.get("year"), "catno": catno, "catnos": catnos,
            "label": labels[0].get("name") if labels else None,
            "formats": ", ".join(filter(None, [f.get("name") for f in rel.get("formats", [])] + descr)),
            "descr": [norm(d) for d in descr], "tracks": tracks,
            "total": sum(t["dur"] or 0 for t in tracks) or None}


def master_versions(mid, fmt):
    params = {"per_page": 100}
    if fmt:
        params["format"] = FORMATS[fmt]["discogs"]
    res = cached(f"mv{mid}{fmt}", lambda: discogs.get(f"https://api.discogs.com/masters/{mid}/versions?" + urllib.parse.urlencode(params)))
    vs = (res or {}).get("versions", [])
    def pop(v):
        c = (v.get("stats") or {}).get("community") or {}
        unofficial = "unofficial" in (v.get("format") or "").lower()
        return (not unofficial, c.get("in_collection", 0) + c.get("in_wantlist", 0) * 0.3)
    vs.sort(key=pop, reverse=True)
    return vs, (res or {}).get("pagination", {}).get("items", len(vs))


def load_pressings(it, job, pinned):
    """Fill it['versions'] (picker) and, unless the user pinned a pressing, choose the most
    collected pressing(s) of the wanted format as the fingerprint(s) to match against."""
    mid = it.get("master_id")
    if not mid:
        return
    job["stage"] = "Loading pressings…"
    vs, total = master_versions(mid, it.get("format"))
    want_c = it.get("country")
    if want_c:
        cvs = [v for v in vs if (v.get("country") or "") == want_c]
        if cvs:
            vs = cvs + [v for v in vs if v not in cvs]
            it["notes"].append(f"{len(cvs)} {want_c} {(it.get('format') or 'release').lower()} pressing{'s' if len(cvs) > 1 else ''} on Discogs")
        else:
            it["notes"].append(f"no {want_c} {(it.get('format') or '').lower()} pressing on Discogs, so all countries are used")
            want_c = None
    if it.get("original"):
        def yr(v):
            m = re.match(r"\d{4}", v.get("released") or "")
            return int(m.group(0)) if m else 9999
        pool = [v for v in vs if not want_c or v.get("country") == want_c]
        first = min((yr(v) for v in pool), default=9999)
        orig = [v for v in pool if yr(v) == first and "reissue" not in (v.get("format") or "").lower()] or [v for v in pool if yr(v) == first]
        vs = orig + [v for v in vs if v not in orig]
        if first != 9999:
            it["first_year"] = first
    it["versions"] = [{"id": v.get("id"), "country": v.get("country"), "year": v.get("released"), "catno": v.get("catno"),
                       "label": v.get("label"), "format": v.get("format"), "thumb": v.get("thumb"),
                       "have": ((v.get("stats") or {}).get("community") or {}).get("in_collection", 0)} for v in vs[:20]]
    it["versions_total"] = total
    if pinned or not vs or not (it.get("format") or it.get("country") or it.get("original")):
        return
    chosen, seen = [], set()
    limit_pool = vs
    if want_c:
        limit_pool = [v for v in vs if v.get("country") == want_c] or vs
    if it.get("original") and it.get("first_year"):
        limit_pool = [v for v in limit_pool if (v.get("released") or "")[:4] == str(it["first_year"])] or limit_pool
    for v in limit_pool:
        k = alnum(v.get("catno") or "") or v.get("id")
        if k in seen:
            continue
        seen.add(k)
        rel = discogs_release(v["id"])
        if rel and rel.get("tracklist"):
            chosen.append(rel)
        if len(chosen) >= 3:
            break
    if chosen:
        keep_fmt = it["format"]
        it["catno"] = None
        fill_from_release(it, chosen[0])
        it["format"] = keep_fmt
        it["pressings"] = [pressing_from_release(r) for r in chosen]
        # Discogs often lists durations on only one pressing: lend them by track title
        known = {norm(t["title"]): t["dur"] for p in it["pressings"] for t in p["tracks"] if t["dur"]}
        for p in it["pressings"]:
            for t in p["tracks"]:
                t["dur"] = t["dur"] or known.get(norm(t["title"]))
            p["total"] = sum(t["dur"] or 0 for t in p["tracks"]) or None
        kind = "original" if it.get("original") else "most common"
        it["notes"].append(f"{kind} {(keep_fmt or 'release').lower()} pressing: {it['pressings'][0]['country'] or '?'} "
                           f"{it['pressings'][0]['catno'] or ''} ({it['pressings'][0]['year'] or '?'})".strip())


def build_terms(it):
    terms = []
    a, t, fmt, c = it["artist"], it["title"], it["format"], it["catno"]
    fterms = FORMATS[fmt]["terms"] if fmt else []
    selft = bool(a and t and self_titled(a, t))
    if selft:                             # "Gil Dobrică - Gil Dobrică": searching the name twice finds nothing
        t = None
    short_t = " ".join(w for w in (t or "").split() if norm(w) not in STOP)[:60] if t else ""
    if a and t:
        terms.append(f"{a} {short_t}")
        for ft in fterms[:2]:          # "cassette" and "tape" both, many rips say "tape"
            terms.append(f"{a} {short_t} {ft}")
        if fterms:                     # wide net: "Cassette Rips\Artist\..." collections
            terms.append(f"{a} {fterms[0]}")
        if fmt == "Cassette":          # 2026-11-13: other ways rippers label tapes ("[MC]", "K7", "tape rip", "Side A")
            terms += [f"{a} {short_t} mc", f"{a} {short_t} tape rip", f"{a} {short_t} k7"]
    if a and not t:
        if fmt == "Cassette":
            fterms = fterms + ["mc", "tape rip", "k7"]
        terms += [f"{a} {ft}" for ft in fterms] or [f"{a} {it['year']}" if it.get("year") else a]
        if selft and fterms:
            terms.insert(0, a)            # the album is the artist's name: plain name first, format words narrow it
        if it.get("year") and fterms:
            terms.insert(0, f"{a} {it['year']}")
    if c:
        core = max(re.findall(r"\d+", c), key=len, default="")
        if re.search(r"[A-Za-z]", c) or len(core) < 4:
            terms.append(re.sub(r"[^\w]+", " ", c).strip())
        else:
            terms.append(f"{a} {core}" if a else core)
    if not terms:
        terms.append(it["raw"])
    seen, out = set(), []
    for x in terms:
        x = re.sub(r"[^\w\s'-]+", " ", x)  # soulseek dislikes punctuation
        x = re.sub(r"\s+", " ", x).strip()
        if x and x.lower() not in seen:
            seen.add(x.lower())
            out.append(x)
    # Romanian/accented names: many shares spell them without diacritics ("Dobrica")
    if out and out[0] != ascii_fold(out[0]) and ascii_fold(out[0]).lower() not in seen:
        out.insert(1, ascii_fold(out[0]))
    return out[:9 if fmt == "Cassette" else 6]


def self_titled(a, t):
    """True when the title only repeats the artist name (self-titled album)."""
    aw, tw = set(norm(a).split()) - STOP, set(norm(t).split()) - STOP
    return bool(tw) and tw <= aw


def ascii_fold(s):
    s = unicodedata.normalize("NFKD", s or "")
    return "".join(c for c in s if not unicodedata.combining(c))


# ---------------------------------------------------------------- soulseek fan-out
# One searcher for every caller (album finder, engine, music availability checks).
# Rate cap (2026-11-11): a 280-searches-in-4-minutes discography sweep got the account kicked by the
# Soulseek server's flood protection, so the caps below are global.
# v3.0: slots are reserved without holding a lock while sleeping; interactive searches go first and
# background checks may use at most BG_MAX of the window; identical text in flight is shared;
# slskd's 409 (= Soulseek server not logged in yet) waits for the reconnect instead of failing.
START_LOCK = threading.Lock()           # kept for old callers; only guards the POST itself now
SEARCH_GAP = 3.0                        # seconds between two search starts
SEARCH_WINDOW, SEARCH_MAX = 600, 100    # at most 100 searches per 10 minutes
BG_MAX = 40                             # of which background (availability) checks may use 40
SEARCH_CACHE_TTL = 900                  # same text again within 15 min -> reuse the earlier results
_search_times = collections.deque()     # (t, background)
_slot_lock = threading.Lock()
_fg_waiting = [0]
_search_cache = {}
_inflight, _inflight_lock = {}, threading.Lock()
_server_state = {"t": 0, "ok": True}


class SearchCancelled(Exception):
    pass


def _soulseek_online(force=False):
    if force or time.time() - _server_state["t"] > 10:
        try:
            _server_state["ok"] = bool((slskd.call("/api/v0/server") or {}).get("isLoggedIn"))
        except Exception:
            _server_state["ok"] = True   # unknown -> let the search call report the real error
        _server_state["t"] = time.time()
    return _server_state["ok"]


def _cancelled(job):
    return bool(job and job.get("cancelled"))


def _note_wait(job, text, msg):
    if job is None:
        return
    p = job.setdefault("progress", {}).setdefault(text, {"responses": 0, "files": 0, "done": False})
    p["waiting"] = msg
    job["stage"] = msg


def _wait_online(job, text, limit=120):
    """slskd is reconnecting to the Soulseek server (it answers 409 meanwhile): wait for it."""
    t0 = time.time()
    while not _soulseek_online(force=True):
        if time.time() - t0 > limit:
            raise RuntimeError("Soulseek is offline (slskd is not logged in to the Soulseek server)")
        if _cancelled(job):
            raise SearchCancelled()
        _note_wait(job, text, f"Soulseek is reconnecting… ({int(time.time() - t0)} s)")
        time.sleep(3)


def _reserve_slot(job, text, background=False):
    if not background:
        with _slot_lock:
            _fg_waiting[0] += 1
    try:
        while True:
            if _cancelled(job):
                raise SearchCancelled()
            with _slot_lock:
                now = time.time()
                while _search_times and now - _search_times[0][0] > SEARCH_WINDOW:
                    _search_times.popleft()
                wait = 0.0
                if _search_times:
                    wait = SEARCH_GAP - (now - _search_times[-1][0])
                if len(_search_times) >= SEARCH_MAX:
                    wait = max(wait, SEARCH_WINDOW - (now - _search_times[0][0]) + 0.5)
                if background:
                    if _fg_waiting[0]:
                        wait = max(wait, 1.0)           # people first
                    bg = [t for t, b in _search_times if b]
                    if len(bg) >= BG_MAX:
                        wait = max(wait, SEARCH_WINDOW - (now - bg[0]) + 0.5)
                if wait <= 0:
                    _search_times.append((now, background))
                    if job is not None and text in job.get("progress", {}):
                        job["progress"][text]["waiting"] = False
                    return
            if wait > 5 and not background:
                _note_wait(job, text, f"Soulseek speed limit: next search in {int(wait)} s")
            time.sleep(min(wait, 2))
    finally:
        if not background:
            with _slot_lock:
                _fg_waiting[0] -= 1


def slsk_start(text, job=None, background=False, timeout_ms=15000, files=10000, responses=400):
    """Start one Soulseek search in slskd and return its id."""
    if not _soulseek_online():
        _wait_online(job, text)
    _reserve_slot(job, text, background)
    for attempt in range(12):
        sid = str(uuid.uuid4())                 # a fresh id per attempt (a reused id is a 409 too)
        body = {"id": sid, "searchText": text, "fileLimit": files, "responseLimit": responses,
                "searchTimeout": timeout_ms, "filterResponses": True, "minimumResponseFileCount": 1}
        try:
            with START_LOCK:
                slskd.call("/api/v0/searches", "POST", body)
            return sid
        except urllib.error.HTTPError as e:
            if e.code == 429:                   # slskd's own creation limit
                time.sleep(2)
                continue
            if e.code == 409:                   # Soulseek server connection is (re)logging in
                _server_state.update(ok=False, t=time.time())
                _wait_online(job, text)
                continue
            raise RuntimeError(f"slskd refused the search: {e}")
    raise RuntimeError("slskd kept refusing the search (busy)")


def slsk_collect(sid, text, job=None, max_s=40, quick=False):
    """Poll a running search until results dry up; always stops and deletes it in slskd."""
    t0, last_change, last_n, st = time.time(), time.time(), -1, {}
    try:
        while time.time() - t0 < max_s:
            time.sleep(1.5)
            if _cancelled(job):
                raise SearchCancelled()
            st = slskd.call(f"/api/v0/searches/{sid}") or {}
            n = st.get("responseCount", 0)
            if job is not None:
                job.setdefault("progress", {})[text] = {"responses": n, "files": st.get("fileCount", 0),
                                                        "done": st.get("isComplete", False)}
            if n != last_n:
                last_n, last_change = n, time.time()
            if st.get("isComplete"):
                break
            if quick:
                continue
            if time.time() - t0 > 12 and time.time() - last_change > 6:  # results dried up
                break
            if n == 0 and time.time() - t0 > 9:  # nothing at all -> likely a blocked phrase
                break
        if not st.get("isComplete"):
            try:
                slskd.call(f"/api/v0/searches/{sid}", "PUT")
                time.sleep(0.8)
            except Exception:
                pass
        return slskd.call(f"/api/v0/searches/{sid}/responses") or []
    finally:
        if job is not None and text in job.get("progress", {}):
            job["progress"][text]["done"] = True
        try:
            slskd.call(f"/api/v0/searches/{sid}", "DELETE")
        except Exception:
            pass


def run_search(text, job=None, background=False, quick=False):
    """Cached + de-duplicated Soulseek search. Raises on errors (callers must not treat that as 0 hits)."""
    key = ("q:" if quick else "") + re.sub(r"\s+", " ", text.lower()).strip()
    if job is not None:
        job.setdefault("progress", {}).setdefault(text, {"responses": 0, "files": 0, "done": False})
    while True:
        hit = _search_cache.get(key) or (_search_cache.get(key[2:]) if quick else None)
        if hit and time.time() - hit[0] < SEARCH_CACHE_TTL:
            if job is not None:
                job["progress"][text] = {"responses": len(hit[1]), "files": 0, "done": True, "cached": True}
            return hit[1]
        with _inflight_lock:
            fl = _inflight.get(key)
            mine = fl is None
            if mine:
                fl = _inflight[key] = {"ev": threading.Event(), "err": None}
        if mine:
            break
        fl["ev"].wait(120)                      # someone else is searching the same text: share it
        if fl["err"]:
            raise RuntimeError(fl["err"])
    try:
        sid = slsk_start(text, job, background, *((8000, 3000, 150) if quick else ()))
        responses = slsk_collect(sid, text, job, max_s=14 if quick else 40, quick=quick)
        now = time.time()
        _search_cache[key] = (now, responses)
        for k in [k for k, v in list(_search_cache.items()) if now - v[0] > SEARCH_CACHE_TTL]:
            _search_cache.pop(k, None)
        return responses
    except Exception as e:
        fl["err"] = "cancelled" if isinstance(e, SearchCancelled) else str(e)
        raise
    finally:
        with _inflight_lock:
            _inflight.pop(key, None)
        fl["ev"].set()


_TAPE = {"mt": 0, "data": {}}


def tape_catalog_hits(it):
    """Cassette folders from the local index (tape-harvest.py) that match the artist (and title words) as pseudo search responses."""
    path = os.path.join(os.environ.get("DATA_DIR", "/data"), "tape-catalog.json")
    try:
        mt = os.path.getmtime(path)
        if mt != _TAPE["mt"]:
            _TAPE["data"], _TAPE["mt"] = json.load(open(path)).get("users", {}), mt
    except Exception:
        return []
    aw = [w for w in norm(it.get("artist") or "").split() if w not in STOP]
    tw = [w for w in norm(it.get("title") or "").split() if w not in STOP]
    if not aw and not tw:
        return []
    need_t = (len(tw) + 1) // 2 if tw else 0
    out = []
    for u, rec in _TAPE["data"].items():
        files = []
        for fn, v in rec["files"].items():
            dn = norm(fn)
            if aw and not all(w in dn for w in aw):
                continue
            if tw and sum(1 for w in tw if w in dn) < need_t:
                continue
            files.append({"filename": fn, "size": v[0], "bitDepth": v[1], "sampleRate": v[2], "length": v[3], "bitRate": v[4]})
        if files:
            out.append({"username": u, "files": files, "lockedFiles": [], "hasFreeUploadSlot": rec.get("slot"),
                        "uploadSpeed": rec.get("speed", 0), "queueLength": rec.get("queue", 0)})
    return out


def score_folders(it, responses_by_term):
    folders = {}
    for term, responses in responses_by_term.items():
        for r in responses:
            for f in r.get("files", []) + r.get("lockedFiles", []):
                fn = f["filename"]
                d, _, name = fn.rpartition("\\")
                key = (r["username"], d)
                g = folders.get(key)
                if not g:
                    g = folders[key] = {"user": r["username"], "dir": d, "files": {}, "freeSlot": r.get("hasFreeUploadSlot"),
                                        "speed": r.get("uploadSpeed", 0), "queue": r.get("queueLength", 0), "terms": set()}
                g["terms"].add(term)
                g["files"][fn] = {"filename": fn, "name": name, "size": f.get("size", 0),
                                  "ext": (name.rsplit(".", 1)[-1].lower() if "." in name else ""),
                                  "bitRate": f.get("bitRate"), "bitDepth": f.get("bitDepth"),
                                  "sampleRate": f.get("sampleRate"), "length": f.get("length"),
                                  "locked": f.get("isLocked", False)}

    a_n = norm(it["artist"] or "")
    a_n2 = a_n[4:] if a_n.startswith("the ") else a_n
    t_words = [w for w in norm(it["title"] or "").split() if w not in STOP]
    fmt_rx = re.compile(FORMATS[it["format"]]["rx"]) if it["format"] else None
    other_fmt = [re.compile(f["rx"]) for n, f in FORMATS.items() if n != it["format"] and n != "CD"]
    cat_a = alnum(it["catno"] or "")
    cat_core = max(re.findall(r"\d+", it["catno"] or ""), key=len, default="")
    tracks = [norm(t["title"]) for t in it["tracks"] if t.get("title")]
    known = [(t, norm(t)) for t in it.get("known_titles", []) if norm(t) and norm(t) != a_n and len(norm(t)) > 2]
    raw_words = [w for w in norm(it["raw"]).split() if w not in STOP]

    out = []
    for g in folders.values():
        files = list(g["files"].values())
        files.sort(key=lambda f: f["filename"].lower())
        audio = [f for f in files if f["ext"] in AUDIO]
        if not audio:
            continue
        segs = g["dir"].split("\\")
        dir_n = norm(g["dir"])
        tail_n = norm(" ".join(segs[-2:]))
        names_n = " ".join(norm(f["name"]) for f in audio)
        reasons, s = [], 0.0

        if a_n:
            if f" {a_n} " in f" {dir_n} " or (a_n2 and f" {a_n2} " in f" {dir_n} "):
                # artist inside a longer phrase like "lady madonna" is weaker
                lead = re.search(r"(^| )(\w+) " + re.escape(a_n2 or a_n) + r"( |$)", dir_n)
                if lead and lead.group(2) not in STOP and not re.search(r"(^|\\)\s*" + re.escape(it["artist"] or "~"), g["dir"], re.I):
                    s += 12; reasons.append(("~artist", f"“{lead.group(2)} {it['artist']}” in folder"))
                else:
                    s += 30; reasons.append(("artist", it["artist"]))
            elif f" {a_n2} " in f" {names_n} ":
                s += 6; reasons.append(("~artist", "artist only in a track name"))
            else:
                s -= 25
        if t_words:
            hit = sum(1 for w in t_words if f" {w} " in f" {tail_n} ")
            frac = hit / len(t_words)
            if frac >= 0.99:
                s += 30; reasons.append(("title", it["title"]))
            elif frac >= 0.5:
                s += 15 * frac; reasons.append(("~title", f"{hit}/{len(t_words)} title words"))
            else:
                s -= 10
        elif known:
            best = max(known, key=lambda k: (f" {k[1]} " in f" {tail_n} ", len(k[1])))
            if best[1] and f" {best[1]} " in f" {tail_n} ":
                s += 10; reasons.append(("title", best[0]))
        if not a_n and not t_words:
            hit = sum(1 for w in raw_words if w in dir_n or w in names_n)
            s += 20 * hit / max(1, len(raw_words))
        if fmt_rx:
            if it["format"] == "Cassette" and re.search(r"\breel\b", dir_n):
                s += 4; reasons.append(("~format", "reel-to-reel tape"))
            elif fmt_rx.search(dir_n) or fmt_rx.search(g["dir"].lower()):
                s += 28; reasons.append(("format", it["format"]))
            elif fmt_rx.search(names_n):
                s += 8; reasons.append(("~format", f"{it['format'].lower()} in file names"))
            else:
                s -= 15
                if any(rx.search(dir_n) for rx in other_fmt):
                    s -= 10
        if it.get("year"):
            if it["year"] in g["dir"]:
                s += 10; reasons.append(("year", it["year"]))
            elif re.search(r"(19|20)\d\d", " ".join(segs[-2:])):
                s -= 6
        if cat_a and len(cat_a) >= 4 and cat_a in alnum(g["dir"]):
            s += 40; reasons.append(("catno", it["catno"]))
        elif cat_core and len(cat_core) >= 4 and re.search(r"(^|\D)" + cat_core + r"(\D|$)", g["dir"]):
            s += 18; reasons.append(("~catno", cat_core))
        if tracks:
            matched = sum(1 for t in tracks if t and any(t in norm(f["name"]) or ratio(t, norm(f["name"])) > 0.75 for f in audio))
            cov = matched / len(tracks)
            g["coverage"] = round(cov * 100)
            s += 25 * cov
            if cov >= 0.8:
                reasons.append(("tracks", f"{matched}/{len(tracks)} tracks"))
            elif matched:
                reasons.append(("~tracks", f"{matched}/{len(tracks)} tracks"))
        if len(audio) >= 4:
            s += 6
        exts = {}
        for f in audio:
            exts[f["ext"]] = exts.get(f["ext"], 0) + 1
        main_ext = max(exts, key=exts.get)
        br = [f["bitRate"] for f in audio if f.get("bitRate")]
        avg_br = int(sum(br) / len(br)) if br else None
        bd = max((f.get("bitDepth") or 0 for f in audio), default=0)
        sr = max((f.get("sampleRate") or 0 for f in audio), default=0)
        if main_ext in LOSSLESS:
            qual = "FLAC" if main_ext == "flac" else main_ext.upper()
            if bd: qual += f" {bd}/{round(sr / 1000, 1) if sr % 1000 else sr // 1000}" if sr else f" {bd}bit"
            s += 6 if it["quality"] in (None, "lossless", "hires") else 0
            if it["quality"] == "hires" and bd >= 24: s += 8
        else:
            qual = f"{main_ext.upper()}" + (f" {avg_br}k" if avg_br else "")
            if avg_br and avg_br >= 300: s += 3
            elif avg_br and avg_br < 192: s -= 4
            if it["quality"] in ("lossless", "hires"): s -= 12
        version = score_version(it, g, audio, files, segs) if any(p["tracks"] for p in it.get("pressings", [])) else None
        locked = all(f["locked"] for f in audio)
        if locked:
            s -= 30; reasons.append(("bad", "locked (buddies only)"))
        if g["freeSlot"]:
            s += 5
        s += min(6, (g["speed"] or 0) / 400000)
        s -= min(8, (g["queue"] or 0) / 25)
        out.append({"user": g["user"], "dir": g["dir"], "dirShort": "\\".join(segs[-3:]), "folder": segs[-1],
                    "files": sorted(files, key=lambda f: f["filename"]), "audioCount": len(audio),
                    "size": sum(f["size"] for f in audio), "length": sum(f.get("length") or 0 for f in audio),
                    "quality": qual, "lossless": main_ext in LOSSLESS, "freeSlot": g["freeSlot"], "speed": g["speed"],
                    "queue": g["queue"], "locked": locked, "score": round(s, 1), "coverage": g.get("coverage"),
                    "reasons": reasons, "terms": sorted(g["terms"])})
        if version:
            pct, verdict, ev, best = version
            avail = (5 if g["freeSlot"] else 0) + min(4, (g["speed"] or 0) / 500000) - min(6, (g["queue"] or 0) / 30)
            qb = 3 if main_ext in LOSSLESS else (1 if avg_br and avg_br >= 256 else 0)
            out[-1].update({"version": pct, "verdict": verdict, "evidence": ev,
                            "score": round(pct + avail + qb - (30 if locked else 0), 1),
                            "pressing": {k: best["p"].get(k) for k in ("id", "country", "catno", "year")}})
            for j, f in enumerate(audio):
                if j in best["filemap"]:
                    f["match"] = best["filemap"][j]

    # collapse identical folders shared by several users -> mirrors
    out.sort(key=lambda x: -x["score"])
    merged, index = [], {}
    for x in out:
        k = (norm(x["folder"]), x["audioCount"], x["quality"].split()[0])
        if k in index:
            index[k]["mirrors"].append({"user": x["user"], "dir": x["dir"], "freeSlot": x["freeSlot"],
                                        "speed": x["speed"], "queue": x["queue"], "score": x["score"]})
            continue
        x["mirrors"] = []
        index[k] = x
        merged.append(x)
    for x in merged:
        if x["mirrors"]:
            x["score"] = round(x["score"] + min(6, 2 * len(x["mirrors"])), 1)
            x["reasons"].append(("mirrors", f"{len(x['mirrors']) + 1} sources"))
    tier = {"exact": 0, "format": 1, "format_other": 2, "album": 3, "other": 4}
    def t(x):
        if x.get("verdict"):
            return tier[x["verdict"]]
        if it.get("format"):   # no tracklist known: format evidence still trumps
            return 1 if any(k == "format" for k, _ in x["reasons"]) else 3
        return 1
    merged.sort(key=lambda x: (t(x), -x["score"]))
    return merged[:150]


# ---------------------------------------------------------------- v2: exact-version matching
QUALIFIERS = {
    "demo": "demo", "demos": "demo", "leak": "leak", "leaked": "leak", "mix": "mix", "mixes": "mix", "remix": "remix",
    "remixes": "remix", "rmx": "remix", "live": "live", "bootleg": "bootleg", "unreleased": "unreleased",
    "instrumental": "instrumental", "instrumentals": "instrumental", "acapella": "a cappella", "acappella": "a cappella",
    "karaoke": "karaoke", "outtakes": "outtakes", "outtake": "outtakes", "sessions": "sessions", "rehearsal": "rehearsal",
    "rehearsals": "rehearsal", "dub": "dub", "edits": "edit", "sampler": "sampler", "megamix": "megamix", "medley": "medley",
    "deluxe": "deluxe", "anniversary": "anniversary", "expanded": "expanded", "tribute": "tribute", "covers": "covers",
    "broadcast": "broadcast", "fm": "broadcast", "radio": "radio", "maxi": "maxi-single", "rehearsals": "rehearsal",
}
OTHER_FMT_RX = {
    "Cassette": r"\b(cd|cdda|cdrip|web|webrip|web ?dl|itunes|spotify|deezer|tidal|qobuz|bandcamp|vinyl|vinil|lp|sacd|dvd|dvda|bluray|blu ray|hdtracks|tr24|hdcd|eac|xld|cuetools)\b",
    "Vinyl": r"\b(cd|cdda|cdrip|web|webrip|web ?dl|itunes|spotify|deezer|tidal|qobuz|cassette|tape|mc|sacd)\b",
    "CD": r"\b(vinyl|vinil|lp|cassette|tape|web|webrip|web ?dl|itunes|spotify|deezer|tidal|qobuz|bandcamp)\b",
}
# Proof that the AUDIO came from the physical format (not just the folder saying so).
# A bare "Cassette"/"Vinyl" in a folder name is only a label; library tools (Picard, Lidarr, beets)
# name folders after the matched edition ("(Album Cassette)", "[US Cassette …]") even for CD rips.
SOURCE_PROOF_RX = {
    "Cassette": r"(?i)(\b(tape|cassette|casette|cassete|kassette|mc|k7)[\s_.-]*(rip|ripped|transfer|transferred|digiti[sz]ed|digiti[sz]ation|capture|dub)\b"
                r"|\b(rip|ripped|transfer(red)?|digiti[sz]ed|recorded|captured)\s+(from|of|off)\s+(an?\s+|the\s+|my\s+|original\s+)?(us\s+|uk\s+)?(tape|cassette|mc)\b"
                r"|\[mc\]|\(mc\)|\bmc\s*rip\b|\b(nakamichi|tascam|teac|aiwa|revox|tandberg|marantz pmd|walkman)\b|\b(sony|denon|pioneer|technics|yamaha|akai)\s*(tc|dr|ct|rs|kx|gx)[\s-]?\w*\d"
                r"|\bdolby\s*(b|c|s)\b|\bdbx\b|\bazimuth\b|оцифровк|кассет\w*\s*(рип|rip)|\bside[\s_-]*a\b.*\bside[\s_-]*b\b)",
    "Vinyl": r"(?i)(\b(vinyl|lp|vinil)[\s_.-]*(rip|ripped|transfer|digiti[sz]ed|capture)\b|\bneedle[\s-]?drop\b|\[lp\]|\(lp\)"
             r"|\b(rip|ripped|transfer(red)?|digiti[sz]ed|recorded)\s+(from|of|off)\s+(an?\s+|the\s+|my\s+|original\s+)?(vinyl|lp|record)\b"
             r"|\b(technics\s*sl|rega|pro-ject|project debut|audio-technica|ortofon|shure\s*m|clearaudio|thorens|vpi|lenco|dual\s*\d)\b|\bstylus\b|\bcartridge\b|\bturntable\b|оцифровк|винил\w*\s*(рип|rip))",
}
LIBRARY_TAG_RX = r"(?i)[\(\[\{]\s*(?:album|ep|single|compilation|live|soundtrack|remix|mixtape)?\s*(?:(?:us|uk|eu|jp|de|fr|ca|au)\s+)?(cassette|vinyl|cd)\b[^\)\]\}]*[\)\]\}]"
SIDE_RX = re.compile(r"^\s*(?:\d+\s*[-._ ]\s*)?(?:side\s*)?([abcd])\s*[-._ ]?\s*(\d{1,2})\b", re.I)


def clean_track_name(name, artist_n, album_n):
    n = name.rsplit(".", 1)[0]
    n = norm(n)
    n = re.sub(r"^(?:cd\s*)?\d{1,3}(?:\s+\d{1,2})?\s+", "", n)        # 01 / 1 01 / cd1 01
    n = re.sub(r"^(?:side\s*)?[abcd]\s?\d{1,2}\s+", "", n)               # A1 / side a 1
    for x in (artist_n, album_n):
        if x and n.startswith(x + " "):
            n = n[len(x) + 1:]
        if x and n.endswith(" " + x):
            n = n[: -len(x) - 1]
    n = re.sub(r"^\d{1,3}\s+", "", n)
    return n.strip()


def lis_len(seq):
    import bisect
    tails = []
    for x in seq:
        i = bisect.bisect_left(tails, x)
        tails[i:i + 1] = [x]
    return len(tails)


def match_pressing(p, audio, artist_n, album_n):
    rel = [(i, norm(t["title"]), t["dur"]) for i, t in enumerate(p["tracks"])]
    files = [(j, clean_track_name(f["name"], artist_n, album_n), f.get("length")) for j, f in enumerate(audio)]
    cand = []
    for i, tn, td in rel:
        for j, fn, fl in files:
            if not tn or not fn:
                continue
            if tn == fn:
                sim = 1.0
            elif re.search(r"(^| )" + re.escape(tn) + r"( |$)", fn):
                extra = len(fn) - len(tn)
                sim = 0.97 if extra < 6 else 0.9 if extra < 25 else 0.82   # "like a prayer 7 remix" vs "like a prayer"
            else:
                sim = ratio(tn, fn)
            if sim >= 0.78:
                if td and fl:  # lengths break ties between e.g. album version and remix
                    sim += 0.05 if abs(fl - td) <= max(4, td * 0.03) else -0.04
                cand.append((sim, i, j))
    cand.sort(reverse=True)
    used_i, used_j, pairs = set(), set(), []
    for sim, i, j in cand:
        if i in used_i or j in used_j:
            continue
        used_i.add(i); used_j.add(j); pairs.append((i, j))
    n_rel = max(1, len(rel))
    cov = len(pairs) / n_rel
    pairs.sort()
    order = lis_len([j for _, j in pairs]) / len(pairs) if len(pairs) >= 3 else None
    diffs = [abs(audio[j]["length"] - rel[i][2]) for i, j in pairs if audio[j].get("length") and rel[i][2]]
    tol_ok = [d for (i, j), d in zip([(i, j) for i, j in pairs if audio[j].get("length") and rel[i][2]], diffs)
              if d <= max(4, rel[i][2] * 0.03)]
    dur_frac = len(tol_ok) / len(diffs) if len(diffs) >= max(2, len(pairs) // 2) else None
    extras = len(audio) - len(pairs)
    pts = 32 * cov
    pts += 8 * order if order is not None else 0
    pts += 22 * dur_frac if dur_frac is not None else 10 * cov
    pts -= min(18, 4 * extras)
    filemap = {j: {"pos": p["tracks"][i]["pos"], "rel": p["tracks"][i]["dur"]} for i, j in pairs}
    return {"pts": pts, "cov": cov, "matched": len(pairs), "n": len(rel), "order": order, "dur_frac": dur_frac,
            "avg_diff": sorted(diffs)[len(diffs) // 2] if diffs else None, "extras": extras, "filemap": filemap, "p": p}


def score_version(it, g, audio, files, segs, tracks_known=True, note=None):
    """Return (version_pct, verdict, evidence[], best-match info)."""
    artist_n = norm(it["artist"] or "")
    album_n = norm(it["title"] or "")
    tail = " ".join(segs[-2:])
    tail_n = norm(tail)
    dir_n = norm(g["dir"])
    other_names = " ".join(norm(f["name"]) for f in files if f["ext"] not in AUDIO)
    audio_names = " ".join(norm(f["name"]) for f in audio)
    ev = []

    if not tracks_known:
        # torrent known only by its title: assume the album if the title names it once
        p0 = next(p for p in it["pressings"] if p["tracks"])
        tn_ = norm(segs[-1])
        named = bool(album_n) and f" {album_n} " in f" {tn_} "
        tag_words = set("flac mp3 m4a alac aac wav ape lossless lossy tracks track image cue log scans scan kbps kbit "
                        "cbr vbr bit bits khz hz hi res hires 16 24 32 44 48 88 96 176 192 320 256 1 2 rip ripped "
                        "remaster remastered edition album original release rerelease re grunge rock pop metal punk "
                        "alternative electronic jazz version full mc lp cd web cassette tape vinyl transfer us usa uk "
                        "japan europe label pressing press and of the".split())
        allowed_w = set(artist_n.split()) | set(album_n.split()) | tag_words
        extra_w = [w for w in tn_.split() if w not in allowed_w and not re.fullmatch(r"\d+", w) and len(w) > 1]
        if len(extra_w) >= 3:
            named = False
        m = re.search(re.escape(it["artist"] or "~") + r"\s*[-–]\s*([^\[\(]+?)\s*(?:[-–(\[]|$)", segs[-1], re.I)
        collection = bool(m and "," in m.group(1)) or bool(re.search(r"\b(discography|anthology|collection|box set|albums)\b", tn_))
        n = len(p0["tracks"])
        ms = [{"pts": (24 if named and not collection else 6), "cov": (0.8 if named and not collection else 0.2),
               "matched": (n if named else 0), "n": n, "order": None, "dur_frac": None, "avg_diff": None, "extras": 0,
               "filemap": {}, "p": p0, "rank": 0, "title_only": True, "collection": collection}]
    else:
        ms = [match_pressing(p, audio, artist_n, album_n) for p in it["pressings"] if p["tracks"]]
        # whole-side rips ("Side A.flac", "Side B.flac"): typical cassette/vinyl transfers
        side_files = [f for f in audio if re.search(r"(?i)\bside[\s_.-]*([abcd12])\b", f["name"])]
        if audio and len(side_files) == len(audio) and len(audio) <= 4:
            for p in [p for p in it["pressings"] if p["tracks"]]:
                sides = {t["pos"][:1].upper() for t in p["tracks"] if re.match(r"[A-Da-d]", t["pos"] or "")}
                n = len(p["tracks"])
                tot_f = sum(f.get("length") or 0 for f in audio)
                dur_ok = (abs(tot_f - p["total"]) <= max(30, p["total"] * 0.04)) if (tot_f and p.get("total")) else None
                if sides and len(sides) == len(audio):
                    ms.append({"pts": 30 + (12 if dur_ok else 0) - (15 if dur_ok is False else 0), "cov": 0.95,
                               "matched": n, "n": n, "order": None, "dur_frac": None, "avg_diff": None, "extras": 0,
                               "filemap": {j: {"pos": "Side " + side_files[j]["name"][-1:], "rel": None} for j in []},
                               "p": p, "side_rip": True, "dur_ok": dur_ok})
    for k, m in enumerate(ms):
        m["rank"] = m["pts"] + (0.5 if k == 0 else 0)   # ties go to the target (first) pressing
    best = max(ms, key=lambda m: m["rank"], default=None)
    if not best:
        return None
    p = best["p"]
    v = best["pts"]
    if best.get("side_rip"):
        ev.append(("ok", f"whole-side rip ({len(audio)} sides), typical tape transfer"))
        if best.get("dur_ok"):
            ev.append(("ok", "total length matches"))
        elif best.get("dur_ok") is False:
            ev.append(("bad", "total length differs"))
    elif best.get("title_only"):
        ev.append(("warn" if not best["collection"] else "bad", note or "tracklist not checked"))
        if best["cov"] < 0.5 and not best["collection"]:
            ev.append(("bad", "title suggests something else"))
        if best["collection"]:
            ev.append(("bad", "several albums in one torrent"))
    elif best["matched"] == best["n"]:
        ev.append(("ok", f"all {best['n']} tracks" + (" in order" if best["order"] == 1 else "")))
    elif best["matched"]:
        ev.append(("ok" if best["cov"] >= 0.8 else "warn", f"{best['matched']}/{best['n']} tracks"))
    else:
        ev.append(("bad", "tracklist doesn't match"))
    if best["extras"] > 0:
        ev.append(("warn", f"{best['extras']} extra track{'s' if best['extras'] > 1 else ''} not on this pressing"))
    if best["dur_frac"] is not None:
        if best["dur_frac"] >= 0.8:
            ev.append(("ok", f"track lengths match (±{best['avg_diff']:.0f}s)"))
        elif best["dur_frac"] >= 0.5:
            ev.append(("warn", f"some track lengths differ"))
        else:
            ev.append(("bad", f"lengths differ (typ. {best['avg_diff']:.0f}s), so it's a different mix/edit"))

    # format evidence
    fmt = it.get("format")
    fpts = 0
    proof_src = None
    if fmt in SOURCE_PROOF_RX:
        hay_src = " ".join([tail, other_names, " ".join(f["name"] for f in audio)])
        m_src = re.search(SOURCE_PROOF_RX[fmt], hay_src)
        if m_src or best.get("side_rip"):
            proof_src = "whole-side files" if best.get("side_rip") and not m_src else m_src.group(0).strip()[:40]
    if fmt:
        rx = re.compile(FORMATS[fmt]["rx"])
        sides = sum(1 for f in audio if SIDE_RX.match(f["name"]))
        if fmt == "Cassette" and re.search(r"\breel\b", tail_n):
            ev.append(("warn", "reel-to-reel, not a cassette")); fpts = 0
        elif rx.search(tail_n) or rx.search(tail.lower()) or (fmt == "Cassette" and "кассет" in tail.lower()):
            if re.search(LIBRARY_TAG_RX, segs[-1]) and not proof_src:
                fpts = 16; ev.append(("warn", f"“{fmt}” only as a library tag (e.g. “(Album {fmt})”), so audio may be a CD rip"))
            else:
                fpts = 25; ev.append(("ok", f"“{fmt}” in name"))
        elif rx.search(dir_n):
            fpts = 18; ev.append(("ok", f"{fmt.lower()} in parent folder"))
        elif rx.search(other_names) or rx.search(audio_names):
            fpts = 14; ev.append(("ok", f"{fmt.lower()} mentioned in files"))
        elif sides >= max(2, len(audio) // 2) and fmt in ("Cassette", "Vinyl"):
            # 2026-11-13: A1/B1 side numbering is just as typical of VINYL: it is no proof for a cassette (0 pts)
            fpts = 10 if fmt == "Vinyl" else 0
            ev.append(("warn", "A/B side numbering (tape or vinyl)" if fmt == "Vinyl" else "A/B side numbering (could be vinyl, not proof of a cassette)"))
        vin_all = re.search(r"\b(vinyl|vinil|vynil|lp|needle ?drop|vinyl ?rip|12 ?inch|7 ?inch)\b",
                            " ".join([dir_n, norm(other_names), norm(" ".join(f["name"] for f in audio))])) if fmt == "Cassette" else None
        if fmt == "Cassette" and vin_all and not proof_src and not re.search(OTHER_FMT_RX[fmt], tail_n):
            fpts -= 25; ev.append(("bad", f"“{vin_all.group(0).upper()}” in the path/files, so it's a vinyl rip, not a cassette"))
        elif re.search(OTHER_FMT_RX[fmt], tail_n):
            m = re.search(OTHER_FMT_RX[fmt], tail_n).group(0)
            fpts -= 22; ev.append(("bad", f"labelled “{m.upper()}”, so it's another format"))
        elif fpts == 0:
            ev.append(("warn", f"format not stated (could be a CD rip)"))
    else:
        fpts = 25
    v += fpts

    # catalog number of this pressing
    cat = p.get("catno") or ""
    hay = alnum(g["dir"]) + " " + alnum(other_names)
    exact_cat = next((c for c in (p.get("catnos") or [cat]) if len(alnum(c)) >= 4 and alnum(c) in hay), None)
    if exact_cat:
        v += 12; ev.append(("ok", f"cat# {exact_cat} matches"))
    else:
        core = max(re.findall(r"\d+", cat), key=len, default="")
        m = re.search(r"(?<!\d)" + core + r"\s*[-.]?\s*(\d)?(?!\d)", g["dir"]) if len(core) >= 4 else None
        if m:
            suf_t = re.search(core + r"\s*[-.]?\s*(\d)\b", cat)
            if m.group(1) and suf_t and m.group(1) != suf_t.group(1):
                v -= 6; ev.append(("warn", f"cat# …{core}-{m.group(1)} is a sibling pressing (target -{suf_t.group(1)})"))
            else:
                v += 6; ev.append(("ok", f"cat# {core} in folder"))
    for val, label in ((p.get("country"), "country"), (str(p.get("year") or ""), "year"), (p.get("label"), "label")):
        if val and len(norm(val)) > 2 and f" {norm(val)} " in f" {dir_n} ":
            v += 2; ev.append(("ok", f"{label} {val}"))

    want_c = it.get("country")
    if want_c:
        al = [a for a in COUNTRIES.get(want_c, []) if len(a) > 2] + [want_c.lower()]
        same = (want_c in ("US", "UK") and re.search(r"\b(" + (r"US|USA|U\.S\.A?\.?" if want_c == "US" else r"UK|U\.K\.") + r")\b", g["dir"])) \
            or any(re.search(r"\b" + re.escape(a) + r"\b", dir_n) for a in al)
        others = [c for c, als in COUNTRIES.items() if c != want_c and (
            (c in ("US", "UK") and re.search(r"\b(" + ("US|USA" if c == "US" else "UK") + r")\b", tail)) or
            any(len(a) > 3 and re.search(r"\b" + re.escape(a) + r"\b", tail_n) for a in als))]
        if same:
            v += 6; ev.append(("ok", f"labelled {want_c}"))
        elif others:
            v -= 10; ev.append(("bad", f"labelled {others[0]} pressing"))
    if it.get("original"):
        if re.search(r"\b(reissue|re issue|repress|remaster(ed)?|re ?master|anniversary|deluxe)\b", tail_n):
            v -= 12; ev.append(("bad", "reissue/remaster, not the original"))
        elif re.search(r"\b(original|first press(ing)?|1st press(ing)?|og)\b", tail_n):
            v += 4; ev.append(("ok", "says original/first press"))
        yrs = [int(y) for y in re.findall(r"\b(19[5-9]\d|20[0-2]\d)\b", tail)]
        fy = it.get("first_year")
        if fy and yrs and min(yrs) > fy + 1 and fy not in yrs:
            v -= 6; ev.append(("warn", f"dated {min(yrs)}, original is {fy}"))

    # different version qualifiers (demo, remix, live…) not part of the release itself
    allowed = set(norm(it["title"] or "").split()) | set(" ".join(p.get("descr", [])).split())
    quals = sorted({QUALIFIERS[w] for w in (tail_n + " " + audio_names).split() if w in QUALIFIERS and w not in allowed})
    if quals:
        v -= 30; ev.append(("bad", "different version: " + ", ".join(quals)))

    artist_ok = not artist_n or f" {artist_n} " in f" {dir_n} " or f" {artist_n} " in f" {audio_names} "
    if not artist_ok:
        v -= 25; ev.append(("bad", "artist not named"))
    title_in_folder = bool(album_n) and f" {album_n} " in f" {tail_n} "

    pct = max(0, min(100, round(v)))
    fmt_ok = bool(fmt) and fpts >= 14      # explicit mention only; A/B sides alone could be vinyl
    if fmt in SOURCE_PROOF_RX:
        if proof_src:
            ev.append(("ok", f"{fmt.lower()} source stated: “{proof_src}”"))
        elif fmt_ok:
            ev.append(("warn", f"nothing says it was ripped from {fmt.lower()} (no “tape rip”, [MC], deck…)"))
    # FORMAT TRUMPS: any rip in the requested format ranks above every other-format folder
    # EXACT needs proof the audio came from the format; a label alone stays in the "format" tier
    if pct >= 78 and fmt_ok and not quals and best["cov"] >= 0.8 and (proof_src or fmt not in SOURCE_PROOF_RX):
        verdict = "exact"
    elif fmt_ok and not quals and artist_ok and (best["cov"] >= 0.6 or (title_in_folder and best["matched"] >= 2)):
        verdict = "format"            # this album in the right format; other pressing / incomplete
    elif fmt_ok and artist_ok and title_in_folder and best["matched"] >= 1:
        verdict = "format_other"      # right format, this album's material but demo/live/remix
    elif best["cov"] >= 0.75 and not quals and fpts >= 0:
        verdict = "album"
    else:
        verdict = "other"
    if len(it["pressings"]) > 1:
        ev.append(("info", f"closest pressing: {p.get('country') or '?'} {p.get('catno') or ''} ({p.get('year') or '?'})"))
    return pct, verdict, ev, best


def wildcard_term(term, it):
    words = term.split()
    a_words = (it.get("artist") or "").split()
    n = len(a_words) if a_words and norm(" ".join(words[:len(a_words)])) == norm(" ".join(a_words)) else 0
    if n >= 2:      # "Depeche Mode Violator" -> "Depeche *ode Violator"
        idx = [i for i in range(1, n) if len(words[i]) > 2] or [1]
    elif n == 1:    # "Madonna cassette" -> "*adonna cassette"
        idx = [0]
    else:           # unknown structure: the first two longer words (a blocked artist name is usually up front)
        idx = [i for i in range(len(words)) if len(words[i]) > 3 and not words[i].isdigit()][:2]
    out = [("*" + w[1:]) if i in idx and len(w) > 1 else w for i, w in enumerate(words)]
    fb = " ".join(out)
    return fb if fb != term else None


# ---------------------------------------------------------------- torrents (Jackett + qBittorrent)
def bdecode(data):
    def dec(i):
        c = data[i:i + 1]
        if c == b"i":
            e = data.index(b"e", i)
            return int(data[i + 1:e]), e + 1
        if c == b"l":
            i += 1; out = []
            while data[i:i + 1] != b"e":
                v, i = dec(i); out.append(v)
            return out, i + 1
        if c == b"d":
            i += 1; out = {}
            while data[i:i + 1] != b"e":
                k, i = dec(i); v, i = dec(i); out[k] = v
            return out, i + 1
        colon = data.index(b":", i)
        n = int(data[i:colon])
        return data[colon + 1:colon + 1 + n], colon + 1 + n
    return dec(0)[0]


def torrent_files(link):
    """Download the .torrent through Jackett and list its files (name, size)."""
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None   # a redirect means Jackett hands back a magnet: no file list available
    req = urllib.request.Request(link, headers={"User-Agent": UA})
    try:
        r = urllib.request.build_opener(NoRedirect).open(req, timeout=20)
    except urllib.error.HTTPError as e:
        if e.code in (301, 302, 303, 307):
            return None
        raise
    with r:
        if "magnet" in r.geturl():
            return None
        data = r.read(4_000_000)
    if not data.startswith(b"d"):
        return None
    info = bdecode(data).get(b"info", {})
    dec = lambda b: b.decode("utf-8", "replace")
    if b"files" in info:
        return [{"path": "/".join(dec(x) for x in f.get(b"path.utf-8", f.get(b"path", []))), "size": f.get(b"length", 0)}
                for f in info[b"files"]]
    return [{"path": dec(info.get(b"name", b"")), "size": info.get(b"length", 0)}]


def jackett_search(term, job):
    """Every torrent site asked separately (engine.fan_out): one slow site can't time the whole search out."""
    job.setdefault("torrent_progress", {})[term] = "searching"
    try:
        res, status = engine.fan_out(term, [3000], deadline=40)
    except Exception as e:
        print("jackett failed", term, e, flush=True)
        job["torrent_progress"][term] = "failed"
        return []
    job["torrent_progress"][term] = f"{len(res)} torrents"
    return res


def archive_search(it, job):
    """Internet Archive audio items about this artist that mention a cassette/tape; returned in Jackett's result shape
    (the item's own .torrent, webseeded by archive.org) so the normal torrent cards, file-list check and download work."""
    a, t = (it.get("artist") or "").strip(), (it.get("title") or "").strip()
    if a and t and self_titled(a, t):
        t = ""
    if not a and not t:
        return []
    clean = lambda x: re.sub(r'["\\()\[\]:^~*?{}!+-]+', " ", x).strip()
    who = clean(a) or clean(t)
    q = f'(creator:({who}) OR title:({who})) AND mediatype:audio AND (cassette OR tape OR mc OR "tape rip")'
    if a and t:
        q += f" AND (title:({clean(t)}) OR description:({clean(t)}) OR subject:({clean(t)}))"
    job.setdefault("torrent_progress", {})["Internet Archive"] = "searching"
    try:
        url = ("https://archive.org/advancedsearch.php?" + urllib.parse.urlencode(
            [("q", q), ("rows", 30), ("output", "json"), ("sort[]", "downloads desc")] +
            [("fl[]", f) for f in ("identifier", "title", "creator", "item_size", "publicdate", "year", "downloads")]))
        docs = (http_json(url, timeout=25) or {}).get("response", {}).get("docs", [])
    except Exception as e:
        print("archive.org failed", e, flush=True)
        job["torrent_progress"]["Internet Archive"] = "failed"
        return []
    out = []
    for d in docs:
        i = d.get("identifier")
        if not i:
            continue
        ttl = d.get("title") or i
        cr = d.get("creator")
        cr = ", ".join(cr) if isinstance(cr, list) else (cr or "")
        out.append({"Title": f"{cr} - {ttl}" if cr and cr.lower() not in ttl.lower() else ttl,
                    "Link": f"https://archive.org/download/{i}/{i}_archive.torrent", "Details": f"https://archive.org/details/{i}",
                    "Size": int(d.get("item_size") or 0), "Seeders": 1, "Peers": 0, "Grabs": d.get("downloads"),
                    "PublishDate": d.get("publicdate"), "Tracker": "Internet Archive", "TrackerId": "archive-org",
                    "Category": [3000], "CategoryDesc": "Audio"})
    job["torrent_progress"]["Internet Archive"] = f"{len(out)} items"
    return out


def score_torrents(it, results, job):
    seen, items = {}, []
    for x in results:
        if not x.get("Title") or not (x.get("Link") or x.get("MagnetUri")):
            continue
        key = (norm(x["Title"]), round((x.get("Size") or 0) / 5e6))
        if key in seen:
            seen[key]["mirrors"].append({"tracker": x.get("Tracker"), "seeders": x.get("Seeders") or 0})
            seen[key]["seeders_total"] += x.get("Seeders") or 0
            if (x.get("Seeders") or 0) > (seen[key]["x"].get("Seeders") or 0):
                seen[key]["x"] = x
            continue
        seen[key] = {"x": x, "mirrors": [], "seeders_total": x.get("Seeders") or 0}
        items.append(seen[key])
    out = []
    for g in items:
        out.append(torrent_card(it, g, None))
    has_tracks = any(p["tracks"] for p in it.get("pressings", []))
    if has_tracks:
        # fetch the file list of the most promising .torrent files to verify the tracklist
        tier = {"exact": 0, "format": 1, "format_other": 2, "album": 3, "other": 4}
        out.sort(key=lambda c: (tier.get(c.get("verdict"), 3), -c["score"]))
        cands = [c for c in out if c["_link"] and not c["_link"].startswith("magnet:")
                 and (c.get("verdict") != "other" or c["score"] > 30)][:10]
        job["stage"] = f"Checking file lists of {len(cands)} torrents…"
        def fetch(c):
            try:
                return c, torrent_files(c["_link"])
            except Exception as e:
                print("torrent fetch failed", c["folder"][:60], repr(e), flush=True)
                return c, None
        with ThreadPoolExecutor(max_workers=5) as ex:
            for c, files in ex.map(fetch, cands):
                if files:
                    new = torrent_card(it, c["_g"], files)
                    c.clear(); c.update(new)
    for c in out:
        c.pop("_g", None)
    return out


def torrent_card(it, g, files):
    x = g["x"]
    title = x["Title"]
    if files:
        fl = [{"filename": f["path"], "name": f["path"].rsplit("/", 1)[-1], "size": f["size"],
               "ext": f["path"].rsplit(".", 1)[-1].lower() if "." in f["path"] else "", "length": None,
               "bitRate": None, "bitDepth": None, "sampleRate": None, "locked": False} for f in files]
    else:
        fl = []
    fl.sort(key=lambda f: f["filename"].lower())
    audio = [f for f in fl if f["ext"] in AUDIO]
    seeders = x.get("Seeders") or 0
    card = {"source": "torrent", "user": x.get("Tracker"), "dir": title, "dirShort": x.get("Tracker") or "",
            "folder": title, "files": fl, "audioCount": len(audio) if files else None,
            "size": x.get("Size") or 0, "length": 0, "quality": torrent_quality(title, audio),
            "lossless": bool(re.search(r"(?i)flac|alac|wav|lossless|ape\b|dsd", title)), "freeSlot": seeders > 0,
            "speed": 0, "queue": 0, "locked": False, "seeders": seeders, "seedersTotal": g["seeders_total"],
            "peers": x.get("Peers") or 0, "details": x.get("Details"), "tracker": x.get("Tracker"),
            "published": (x.get("PublishDate") or "")[:10], "mirrors": [], "trackers": g["mirrors"],
            "reasons": [], "terms": [], "verified": bool(files), "_link": x.get("Link") or x.get("MagnetUri"),
            "_g": g}
    if any(p["tracks"] for p in it.get("pressings", [])):
        fake = {"dir": title}
        image_rip = files and len(audio) <= 2 and any(f["ext"] == "cue" for f in fl)
        r = score_version(it, fake, audio, fl, [title], tracks_known=bool(files) and not image_rip,
                          note=("single-image rip + cue (tracks not listed)" if image_rip else
                                None if files else "tracklist not checked (title only)"))
        if r:
            pct, verdict, ev, best = r
            card.update({"version": pct, "verdict": verdict, "evidence": ev,
                         "pressing": {k: best["p"].get(k) for k in ("id", "country", "catno", "year")}})
            for j, f in enumerate(audio):
                if j in best.get("filemap", {}):
                    f["match"] = best["filemap"][j]
            card["score"] = round(pct + min(8, 2.2 * (seeders ** 0.5)) - (25 if seeders == 0 else 0), 1)
            return card
    # no tracklist known: simple relevance
    tn = norm(title)
    sc = 0
    if it.get("artist") and norm(it["artist"]) in tn: sc += 30; card["reasons"].append(("artist", it["artist"]))
    if it.get("title") and norm(it["title"]) in tn: sc += 30; card["reasons"].append(("title", it["title"]))
    if it.get("format") and (re.search(FORMATS[it["format"]]["rx"], tn) or "кассет" in title.lower()):
        sc += 28; card["reasons"].append(("format", it["format"]))
    card["score"] = round(sc + min(8, 2.2 * (seeders ** 0.5)) - (25 if seeders == 0 else 0), 1)
    return card


def torrent_quality(title, audio):
    t = title.lower()
    m = re.search(r"(24|16)\s*[/-]\s*(44[.,]1|48|88[.,]2|96|176[.,]4|192)", t)
    if "flac" in t or (audio and audio[0]["ext"] == "flac"):
        return "FLAC" + (f" {m.group(1)}/{m.group(2).replace(',', '.')}" if m else "")
    m3 = re.search(r"(320|256|192|128)\s*k", t)
    if "mp3" in t or (audio and audio[0]["ext"] == "mp3"):
        return "MP3" + (f" {m3.group(1)}k" if m3 else "")
    if "dsd" in t or "sacd" in t:
        return "DSD"
    return (audio[0]["ext"].upper() if audio else "?")


class QBit:
    def __init__(self):
        self.cookie, self.lock, self.cat_ok = None, threading.Lock(), False

    def _req(self, path, data):
        body = urllib.parse.urlencode(data).encode()
        h = {"User-Agent": UA, "Referer": QBIT}
        if self.cookie:
            h["Cookie"] = self.cookie
        req = urllib.request.Request(QBIT + path, data=body, headers=h, method="POST")
        with urllib.request.urlopen(req, timeout=30) as r:
            sc = r.headers.get("Set-Cookie")
            if sc:
                self.cookie = sc.split(";")[0]
            return r.read().decode()

    def call(self, path, data):
        with self.lock:
            for attempt in (0, 1):
                if not self.cookie:
                    body = self._req("/api/v2/auth/login", {"username": QBIT_USER, "password": QBIT_PASS}).strip()
                    if "fail" in body.lower() or not self.cookie:   # qBit 5.x answers 204 + cookie, older "Ok."
                        self.cookie = None
                        raise ValueError("qBittorrent login failed")
                try:
                    return self._req(path, data)
                except urllib.error.HTTPError as e:
                    if e.code == 403 and attempt == 0:
                        self.cookie = None
                        continue
                    raise

    def add(self, url, category, tags=None):
        try:
            d = {"urls": url, "category": category}
            if tags:
                d["tags"] = tags
            r = self.call("/api/v2/torrents/add", d).strip()
        except urllib.error.HTTPError as e:
            if e.code == 409:
                return "duplicate"
            if e.code == 415:
                raise ValueError("qBittorrent couldn't read the torrent file")
            raise
        # qBit <5.1 answers "Ok."/"Fails."; 5.x answers JSON counts, e.g. {"failure_count":0,"pending_count":1,...}
        try:
            j = json.loads(r)
        except ValueError:
            j = None
        if isinstance(j, dict):
            if j.get("failure_count", 0) and not (j.get("success_count", 0) or j.get("pending_count", 0)):
                raise ValueError("qBittorrent refused the torrent (already added, or link unusable)")
            return "added"
        if r.lower().startswith("fails"):
            raise ValueError("qBittorrent refused the torrent (already added, or link unusable)")
        return "added"


    def add_file(self, blob, category, tags=None):
        """Upload a .torrent file instead of a link (Smart Search fetches it first so a refusal by the tracker is reported)."""
        self.call("/api/v2/app/version", {})          # makes sure we're logged in
        bnd = "----ss" + os.urandom(8).hex()
        parts = [f'--{bnd}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
                 for k, v in (("category", category), ("tags", tags or "")) if v]
        parts.append(f'--{bnd}\r\nContent-Disposition: form-data; name="torrents"; filename="file.torrent"\r\n'
                     f'Content-Type: application/x-bittorrent\r\n\r\n'.encode() + blob + b"\r\n")
        body = b"".join(parts) + f"--{bnd}--\r\n".encode()
        h = {"User-Agent": UA, "Referer": QBIT, "Cookie": self.cookie or "", "Content-Type": f"multipart/form-data; boundary={bnd}"}
        with self.lock:
            try:
                with urllib.request.urlopen(urllib.request.Request(QBIT + "/api/v2/torrents/add", data=body, headers=h, method="POST"), timeout=30) as r:
                    res = r.read().decode().strip()
            except urllib.error.HTTPError as e:
                if e.code == 409:
                    return "duplicate"
                if e.code == 415:
                    raise ValueError("qBittorrent couldn't read the torrent file")
                raise
        try:
            j = json.loads(res)
        except ValueError:
            j = None
        if (isinstance(j, dict) and j.get("failure_count", 0) and not (j.get("success_count", 0) or j.get("pending_count", 0))) \
                or res.lower().startswith("fails"):
            raise ValueError("qBittorrent refused the torrent (already added?)")
        return "added"


qbit = QBit()


# ---------------------------------------------------------------- jobs
JOBS = {}
POOL = ThreadPoolExecutor(max_workers=12)


def run_job(jid, q):
    job = JOBS[jid]
    try:
        job["stage"] = "Understanding query…"
        it = interpret(q, job)
        if it.get("ambiguous"):
            job["interpretation"] = it
            job.update(results=[], state="done", stage="Pick a release")
            return
        it["terms"] = build_terms(it)
        job["interpretation"] = it
        job["stage"] = "Searching Soulseek…"
        job["progress"] = {t: {"responses": 0, "files": 0, "done": False} for t in it["terms"]}
        tor_fut = None
        if JACKETT and JACKETT_KEY:
            a, t = it.get("artist"), it.get("title")
            if a and t and self_titled(a, t):
                t = None
            jterms = [f"{a} {t}" if a and t else (f"{a} {(it.get('format') or '').lower()}".strip() if a else it["raw"])]
            if it.get("pinned") and it.get("catno"):
                jterms.append(it["catno"])
            jterms = [re.sub(r"[^\w\s'-]+", " ", x).strip() for x in jterms]
            job["torrent_terms"] = jterms
            if it.get("format") == "Cassette" and (a or t):      # 2026-11-13: tape labels torrent sites use, incl. RuTracker's "кассета"
                base_q = re.sub(r"[^\w\s'-]+", " ", f"{a} {t}" if a and t else (a or t)).strip()
                jterms += [f"{base_q} cassette", f"{base_q} MC", f"{base_q} кассета"]
                job["torrent_terms"] = jterms
            is_tape = it.get("format") == "Cassette"
            tor_fut = POOL.submit(lambda: [r for jt in jterms for r in jackett_search(jt, job)] + (archive_search(it, job) if is_tape else []))
        futs = {t: POOL.submit(run_search, t, job) for t in it["terms"]}
        res, failed = {}, {}
        for t, fu in futs.items():
            try:
                res[t] = fu.result()
            except SearchCancelled:
                raise
            except Exception as e:
                print("search failed", t, e, flush=True)
                res[t], failed[t] = [], str(e)
        if failed and len(failed) == len(futs):
            job.setdefault("errors", []).append("Soulseek: " + next(iter(failed.values())))
        # The Soulseek server silently drops searches containing banned phrases
        # (e.g. some big artists). A "*" wildcard on a word gets around it.
        def genuine_zero(t):  # a shorter term with the same words found plenty -> the zero is real
            tw = set(norm(t).split())
            return any(v and set(norm(o).split()) < tw for o, v in res.items())
        retry = {}
        for t in [t for t, v in res.items() if not v and t not in failed and not genuine_zero(t)]:
            fb = wildcard_term(t, it)
            if fb and fb not in res and fb not in retry.values():
                retry[t] = fb
        if retry:
            # show what we have while the wildcard retries run (in parallel, not one after another)
            if any(res.values()):
                early = score_folders(it, res)
                for r in early:
                    r.setdefault("source", "slsk")
                job["results"], job["partial"] = early, True
            job["stage"] = "Some phrases are blocked on Soulseek — retrying " + ", ".join(f"“{fb}”" for fb in retry.values()) + "…"
            for fb in retry.values():
                job["progress"][fb] = {"responses": 0, "files": 0, "done": False}
            rfuts = {t: POOL.submit(run_search, fb, job) for t, fb in retry.items()}
            for t, fu in rfuts.items():
                fb = retry[t]
                try:
                    res[fb] = fu.result()
                except SearchCancelled:
                    raise
                except Exception as e:
                    print("fallback failed", fb, e, flush=True)
                    res[fb] = []
                if res[fb]:
                    it["notes"].append(f"Soulseek blocks “{t}” → searched “{fb}”")
                    it["terms"].append(fb)
        if it.get("format") == "Cassette":
            cat_hits = tape_catalog_hits(it)
            if cat_hits:
                res["tape index"] = cat_hits
                job["progress"]["tape index"] = {"responses": len(cat_hits), "files": sum(len(r["files"]) for r in cat_hits), "done": True}
                it["notes"].append(f"+ {len(cat_hits)} user(s) from the local cassette-rip index (shares seen in earlier searches; may be offline)")
        job["stage"] = "Ranking folders…"
        results = score_folders(it, res)
        for r in results:
            r.setdefault("source", "slsk")
        job["results"], job["partial"] = results, True
        if any(p["tracks"] for p in it.get("pressings", [])):
            # browse the full folder of the best candidates: search hits only list matching files
            cands = [r for r in results if not r["locked"]][:10]
            job["stage"] = f"Verifying the top {len(cands)} folders against the pressing…"
            job["results"] = results
            def browse(r):
                try:
                    listing = slskd.call(f"/api/v0/users/{urllib.parse.quote(r['user'])}/directory", "POST",
                                         {"directory": r["dir"]}, timeout=20)
                    fl = [dict(f, filename=r["dir"] + "\\" + f["filename"]) for d in (listing or []) for f in d.get("files", [])]
                    return {"username": r["user"], "files": fl, "hasFreeUploadSlot": r["freeSlot"],
                            "uploadSpeed": r["speed"], "queueLength": r["queue"]} if fl else None
                except Exception as e:
                    print("verify browse failed", r["user"], e, flush=True)
                    return None
            with ThreadPoolExecutor(max_workers=5) as ex:
                virt = [v for v in ex.map(browse, cands) if v]
            verified = {(v["username"], v["files"][0]["filename"].rpartition("\\")[0]) for v in virt}
            res["__verify__"] = virt
            results = score_folders(it, res)
            for r in results:
                r["verified"] = (r["user"], r["dir"]) in verified
                r["terms"] = [t for t in r["terms"] if t != "__verify__"]
        for r in results:
            r.setdefault("source", "slsk")
        if tor_fut:
            job["results"] = results
            job["stage"] = "Waiting for torrent sites…"
            try:
                traw = tor_fut.result(timeout=200)
            except Exception as e:
                print("jackett job failed", e, flush=True)
                job.setdefault("errors", []).append("Torrent sites didn't answer in time")
                traw = []
            job["stage"] = f"Ranking {len(traw)} torrents…"
            tor = score_torrents(it, traw, job)
            job["torrent_links"] = {}
            for k, c in enumerate(tor):
                c["tid"] = str(k)
                job["torrent_links"][str(k)] = c.pop("_link")
            job["torrent_stats"] = {"raw": len(traw), "unique": len(tor)}
            tier = {"exact": 0, "format": 1, "format_other": 2, "album": 3, "other": 4}
            def t_of(x):
                if x.get("verdict"):
                    return tier[x["verdict"]]
                if it.get("format"):
                    return 1 if any(k == "format" for k, _ in x["reasons"]) else 3
                return 1
            tor = [c for c in tor if c.get("verdict") != "other" or c["score"] > 20][:100]
            results = sorted(results + tor, key=lambda x: (t_of(x), -x["score"]))
        job["results"] = results
        res.pop("__verify__", None)
        job["stats"] = {"responses": sum(len(v) for v in res.values()),
                        "files": sum(len(r.get("files", [])) for v in res.values() for r in v)}
        job["partial"] = False
        job["stage"] = "Done"
        job["state"] = "done"
    except SearchCancelled:
        job["state"], job["stage"] = "cancelled", "Cancelled"
    except ValueError as e:
        job["state"], job["error"] = "error", str(e)
    except Exception as e:
        import traceback; traceback.print_exc()
        job["state"], job["error"] = "error", str(e) or e.__class__.__name__
    finally:
        if job.get("state") == "running":
            job["state"] = "error"
        job["v"] = job.get("v", 0) + 1


def start_job(q):
    jid = uuid.uuid4().hex[:12]
    JOBS[jid] = {"id": jid, "q": q, "state": "running", "stage": "Starting…", "progress": {}, "interpretation": None,
                 "results": None, "created": time.time(), "errors": [], "cancelled": False, "partial": False}
    for k in [k for k, v in list(JOBS.items()) if time.time() - v["created"] > 2 * 3600]:
        JOBS.pop(k, None)
    threading.Thread(target=run_job, args=(jid, q), daemon=True).start()
    return jid


def download(user, directory, files):
    if not files:
        try:
            listing = slskd.call(f"/api/v0/users/{urllib.parse.quote(user)}/directory", "POST", {"directory": directory}, timeout=40)
            files = [{"filename": directory + "\\" + f["filename"], "size": f["size"]}
                     for d in (listing or []) for f in d.get("files", [])]
        except Exception as e:
            print("browse failed, using search files", e, flush=True)
            files = None
    if not files:
        raise ValueError("could not list folder")
    slskd.call(f"/api/v0/transfers/downloads/{urllib.parse.quote(user)}", "POST",
               [{"filename": f["filename"], "size": f["size"]} for f in files], timeout=60)
    return len(files)


# ---------------------------------------------------------------- web
LOGIN_FAILS = {}      # ip -> [failure times]


def make_cookie():
    exp = str(int(time.time()) + 30 * 86400)
    return exp + "." + hmac.new(SECRET, exp.encode(), hashlib.sha256).hexdigest()


def valid_cookie(c):
    try:
        exp, sig = c.split(".")
        return int(exp) > time.time() and hmac.compare_digest(sig, hmac.new(SECRET, exp.encode(), hashlib.sha256).hexdigest())
    except Exception:
        return False


class H(BaseHTTPRequestHandler):
    def log_message(self, fmt, *a):
        pass

    def authed(self):
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == "ss" and valid_cookie(v):
                return True
        return False

    def send(self, code, body, ctype="application/json", extra=None):
        data = body if isinstance(body, bytes) else (json.dumps(body) if ctype == "application/json" else body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype + ("; charset=utf-8" if "text" in ctype or "json" in ctype else ""))
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > (20_000_000 if self.path.startswith("/api/x/ctl/upload") else 1_000_000):     # a cover picture may be large
            raise ValueError("body too large")
        return json.loads(self.rfile.read(n) or b"{}") if n else {}

    def send_job(self, job, qs, hide=("torrent_links",)):
        """Job snapshot; the page sends ?h=<hash of the last one> and gets {unchanged} when nothing moved."""
        snap = {k: v for k, v in dict(job).items() if k not in hide and not k.startswith("_")}
        data = json.dumps(snap, default=str)
        h = hashlib.md5(data.encode()).hexdigest()[:12]
        if qs.get("h") == h:
            return self.send(200, {"unchanged": True, "h": h, "state": snap.get("state")})
        out = ('{"h":"%s",' % h + data[1:]) if data.startswith("{") and len(data) > 2 else data
        return self.send(200, out.encode(), "application/json")

    def do_GET(self):
        p = urllib.parse.urlparse(self.path)
        if p.path in ("/album", "/album.html"):      # v3: the album finder lives in the main app (#/album); keep old links working
            return self.send(200, b"""<!doctype html><meta charset="utf-8"><script>
var h = decodeURIComponent(location.hash.slice(1)), q = {};
if (h.indexOf("q=") === 0) q.q = h.slice(2); else if (h.indexOf("job=") === 0) q.job = h.slice(4);
location.replace("/#/album" + (Object.keys(q).length ? "?" + new URLSearchParams(q) : ""));
</script>""", "text/html")
        if p.path in ("/", "/index.html", "/v2", "/v2/"):
            with open(os.path.join(HERE, "index.html"), "rb") as f:
                return self.send(200, f.read(), "text/html")
        if p.path == "/deck/cover":       # Deck: an album's own cover.jpg from the library (read-only mount), exact and fast
            if not self.authed():
                return self.send(401, {"error": "login"})
            n = os.path.basename(urllib.parse.parse_qs(p.query).get("n", [""])[0])
            for f in ("cover.jpg", "cover.png", "folder.jpg", "front.jpg"):
                fp = os.path.join(os.environ.get("LIBRARY_DIR", "/media"), "music", n, f)
                if n and os.path.isfile(fp):
                    with open(fp, "rb") as fh:
                        return self.send(200, fh.read(), "image/png" if fp.endswith(".png") else "image/jpeg", {"Cache-Control": "private, max-age=600"})
            return self.send(404, {"error": "no cover"})
        if p.path in ("/hub", "/hub/") or p.path.startswith("/hub/"):   # Media Hub (renamed Deck, 2026-11-30): /hub/ = same app as /deck/
            p = p._replace(path="/deck" + p.path[4:])
        if p.path == "/deck" or p.path.startswith("/deck/"):     # Media Hub (was Deck): the iPhone Home Screen app (2026-11-30), files in ./deck
            name = p.path[6:] or "index.html"
            types = {".html": "text/html", ".png": "image/png", ".webmanifest": "application/manifest+json", ".svg": "image/svg+xml"}
            ext = os.path.splitext(name)[1]
            if p.path == "/deck" or "/" in name or ext not in types:
                if p.path == "/deck":
                    self.send_response(301); self.send_header("Location", "/deck/"); self.send_header("Content-Length", "0"); return self.end_headers()
                name, ext = "index.html", ".html"
            try:
                with open(os.path.join(HERE, "deck", name), "rb") as f:
                    return self.send(200, f.read(), types[ext])
            except OSError:
                return self.send(404, {"error": "not found"})
        if p.path == "/favicon.svg":
            return self.send(200, b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><rect width="64" height="64" rx="14" fill="#6d5dfc"/><circle cx="28" cy="28" r="13" fill="none" stroke="#fff" stroke-width="6"/><path d="M38 38l12 12" stroke="#fff" stroke-width="7" stroke-linecap="round"/></svg>', "image/svg+xml")
        if p.path in ("/apple-touch-icon.png", "/apple-touch-icon-precomposed.png", "/icon-512.png"):
            name = "icon-512.png" if p.path == "/icon-512.png" else "apple-touch-icon.png"
            with open(os.path.join(HERE, name), "rb") as f:
                return self.send(200, f.read(), "image/png")
        if p.path == "/manifest.webmanifest":
            return self.send(200, json.dumps({
                "name": "Smart Search", "short_name": "Smart Search", "start_url": "/", "scope": "/",
                "display": "standalone", "background_color": "#0f1115", "theme_color": "#0f1115",
                "icons": [{"src": "/apple-touch-icon.png", "sizes": "180x180", "type": "image/png"},
                          {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png"}]}).encode(),
                "application/manifest+json")
        if p.path == "/api/me":
            return self.send(200, {"authed": self.authed(), "slskd": SLSKD_PUBLIC})
        if not self.authed():
            return self.send(401, {"error": "login"})
        if p.path.startswith("/api/x/"):
            qs = {k: v[0] for k, v in urllib.parse.parse_qs(p.query).items()}
            code, body = engine.handle(self, "GET", p.path, qs, {})
            if code == 302:
                self.send_response(302)
                self.send_header("Location", body["location"])
                self.send_header("Cache-Control", "public, max-age=604800")
                self.send_header("Content-Length", "0")
                return self.end_headers()
            return self.send(code, body)
        if p.path.startswith("/api/job/"):
            job = JOBS.get(p.path.rsplit("/", 1)[-1])
            if not job:
                return self.send(404, {"error": "This search has expired — run it again."})
            return self.send_job(job, {k: v[0] for k, v in urllib.parse.parse_qs(p.query).items()})
        self.send(404, {"error": "not found"})

    def client_ip(self):
        ip = self.client_address[0]
        if ip in ("127.0.0.1", "::1"):           # behind Caddy: the real address is the last X-Forwarded-For hop
            ip = (self.headers.get("X-Forwarded-For") or ip).split(",")[-1].strip()
        return ip

    def do_POST(self):
        p = urllib.parse.urlparse(self.path)
        if p.path not in ("/api/login", "/api/logout") and not self.authed():
            return self.send(401, {"error": "login"})
        try:
            b = self.body()
        except Exception:
            return self.send(400, {"error": "bad request"})
        if p.path == "/api/login":
            ip = self.client_ip()
            fails = [t for t in LOGIN_FAILS.get(ip, []) if time.time() - t < 900]
            LOGIN_FAILS[ip] = fails
            if len(fails) >= 5:                 # 5 wrong passwords -> 15 min lockout per address
                return self.send(429, {"error": "Too many wrong passwords — try again in 15 minutes"})
            try:
                slskd.login(b.get("username", ""), b.get("password", ""))
            except urllib.error.HTTPError as e:
                time.sleep(1)
                if e.code in (400, 401, 403):
                    LOGIN_FAILS.setdefault(ip, []).append(time.time())
                    print(f"login failed from {ip}", flush=True)
                    return self.send(403, {"error": "Wrong username or password"})
                return self.send(502, {"error": f"slskd answered {e.code} — try again in a moment"})
            except Exception:
                return self.send(502, {"error": "Can't reach slskd to check the password — is it running?"})
            return self.send(200, {"ok": True}, extra={"Set-Cookie": f"ss={make_cookie()}; Path=/; Max-Age={30*86400}; HttpOnly; SameSite=Lax" + ("; Secure" if COOKIE_SECURE or (self.headers.get("X-Forwarded-Proto") or "").lower() == "https" else "")})
        if p.path == "/api/logout":
            return self.send(200, {"ok": True}, extra={"Set-Cookie": "ss=; Path=/; Max-Age=0"})
        if not self.authed():
            return self.send(401, {"error": "login"})
        if p.path.startswith("/api/x/"):
            return self.send(*engine.handle(self, "POST", p.path, {}, b))
        if p.path.startswith("/api/cancel/"):
            job = JOBS.get(p.path.rsplit("/", 1)[-1]) or engine.JOBS.get(p.path.rsplit("/", 1)[-1])
            if job and job.get("state") == "running":
                job["cancelled"] = True
            return self.send(200, {"ok": True})
        if p.path == "/api/search":
            q = (b.get("q") or "").strip()
            if not q:
                return self.send(400, {"error": "empty"})
            return self.send(200, {"id": start_job(q[:200])})
        if p.path == "/api/torrent":
            job = JOBS.get(b.get("job") or "")
            link = job and job.get("torrent_links", {}).get(str(b.get("tid")))
            if not link:
                return self.send(404, {"error": "torrent link expired, search again"})
            try:
                cat, c = engine.qbit_category("music")
                st = qbit.add(link, cat)
                return self.send(200, {"ok": True, "status": st, "category": cat, "path": c["dest"]})
            except Exception as e:
                return self.send(502, {"error": str(e)})
        if p.path == "/api/download":
            try:
                n = download(b["user"], b["dir"], b.get("files"))
                return self.send(200, {"queued": n})
            except Exception as e:
                return self.send(502, {"error": str(e)})
        self.send(404, {"error": "not found"})


SLSKD_PUBLIC = os.environ.get("SLSKD_PUBLIC_URL", "")
if not os.environ.get("SECRET"):
    print("WARNING: SECRET is not set, every restart signs everyone out", flush=True)

import sys
import engine
engine.bind(sys.modules[__name__])

if __name__ == "__main__":
    print(f"smartsearch on :{PORT} -> {SLSKD}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()
