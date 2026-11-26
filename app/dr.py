"""Dynamic Range Database (dr.loudness-war.info) lookup for the Music tab.

lookup(artist, title) -> every DR-DB entry whose album matches the title, with DR, min/max DR,
codec and source (CD / Vinyl / Download / SACD ...). The site has no API, so the artist's list pages
are scraped politely (<= 25 pages, 3 at a time) and cached for 7 days.
"""
import html, re, time, urllib.parse, urllib.request, threading
from concurrent.futures import ThreadPoolExecutor

BASE = "https://dr.loudness-war.info"
UA = "SmartSearch/1.0 (self-hosted)"
MAX_PAGES = 25
ROW = re.compile(r"<tr>\s*(<td>.*?)</tr>", re.S)
_lock = threading.Lock()
_last = [0.0]


def _get(url):
    with _lock:                       # one request every 0.4 s, whatever the thread
        wait = _last[0] + 0.4 - time.time()
        if wait > 0:
            time.sleep(wait)
        _last[0] = time.time()
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.read().decode("utf-8", "replace")


def _rows(page):
    out = []
    for r in ROW.findall(page):
        tds = re.findall(r"<td[^>]*>(.*?)</td>", r, re.S)
        if len(tds) < 8:
            continue
        a = re.search(r'href="/album/view/(\d+)"[^>]*>(.*?)</a>', tds[1], re.S)
        if not a:
            continue
        num = lambda s: (lambda m: int(m.group(1)) if m else None)(re.search(r"(\d+)", re.sub(r"<[^>]+>", "", s)))
        text = lambda s: html.unescape(re.sub(r"<[^>]+>", "", s)).strip()
        out.append({"id": int(a.group(1)), "artist": text(tds[0]), "album": html.unescape(re.sub(r"<[^>]+>", "", a.group(2))).strip(),
                    "year": text(tds[2]), "dr": num(tds[3]), "dr_min": num(tds[4]), "dr_max": num(tds[5]),
                    "codec": text(tds[6]), "source": text(tds[7])})
    return out


def artist_entries(artist):
    q = urllib.parse.quote(artist)
    first = _get(f"{BASE}/?artist={q}")
    rows = _rows(first)
    pages = [int(x) for x in re.findall(r'/album/list/(\d+)\?artist=', first)]
    last = min(max(pages) if pages else 1, MAX_PAGES)

    def page(n):
        try:
            return _rows(_get(f"{BASE}/album/list/{n}?artist={q}"))
        except Exception:
            return []
    if last > 1:
        with ThreadPoolExecutor(max_workers=3) as ex:
            for part in ex.map(page, range(2, last + 1)):
                rows += part
    return {"rows": rows, "truncated": (max(pages) if pages else 1) > MAX_PAGES}


def _base(t):
    t = html.unescape(t or "").lower()
    t = re.sub(r"\((?:[^)]*(?:disc|cd|lp)\s*\d+[^)]*)\)", " ", t)          # (Disc 2)
    t = re.sub(r"[\(\[][^)\]]*(?:remaster|edition|deluxe|expanded|anniversary|reissue|mono|stereo|mfsl|dcc|japan|bonus|version|mix|dsd|sacd|24)[^)\]]*[\)\]]", " ", t)
    t = re.sub(r"\b(remastered|remaster|deluxe edition|special edition|expanded edition)\b", " ", t)
    return re.sub(r"[^a-z0-9]+", " ", re.sub(r"^the\s+", "", t.strip())).strip()


def _same(a, b):
    if not a or not b:
        return False
    if a == b:
        return True
    return (a.startswith(b + " ") or b.startswith(a + " ")) and min(len(a), len(b)) >= 5


def lookup(artist, title, cache):
    artist = (artist or "").strip()
    if not artist or not (title or "").strip():
        raise ValueError("artist and title are required")
    data = cache("dr:" + artist.lower(), lambda: artist_entries(artist))
    want = _base(title)
    a_n = re.sub(r"[^a-z0-9]+", " ", artist.lower()).strip()
    hits = []
    for r in data["rows"]:
        ra = re.sub(r"[^a-z0-9]+", " ", r["artist"].lower()).strip()
        if a_n not in ra and ra not in a_n:
            continue
        if _same(_base(r["album"]), want):
            hits.append(dict(r, url=f"{BASE}/album/view/{r['id']}"))
    hits.sort(key=lambda r: (-(r["dr"] or 0), r["year"]))
    vinyl = [h for h in hits if "vinyl" in h["source"].lower() or "lp" in h["source"].lower()]
    digital = [h for h in hits if h not in vinyl]
    return {"artist": artist, "title": title, "count": len(hits), "digital": digital, "vinyl": vinyl,
            "all_total": len(data["rows"]), "truncated": data["truncated"],
            "artist_url": f"{BASE}/?artist={urllib.parse.quote(artist)}"}
