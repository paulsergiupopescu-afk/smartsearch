"""shoplink.py — Amazon / eBay links in Media Hub search (2026-11-30).

Paste a product link (or the text the Amazon / eBay app shares: "Check out this listing: <title> https://ebay.us/…")
and get back what the item is — exact title, artist, format, year, label, catalogue number — plus several search
queries from most exact to loosest, so the app can try one after another until something is found.
  GET /api/x/linkinfo?u=<link or shared text>
Only plain page fetches with a normal phone-browser User-Agent; when a shop refuses the page, the title comes from the
shared text or from the link itself.
"""
import gzip, html, json, re, time, urllib.parse, urllib.request

UA = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 Mobile/15E148 Safari/604.1"
LINK = re.compile(r"https?://(?:[\w-]+\.)*(?:amazon\.[a-z.]{2,6}|amzn\.(?:to|eu|asia)|a\.co|ebay\.[a-z.]{2,6}|ebay\.us|discogs\.com)/\S*", re.I)
S = None         # server module (Discogs / MusicBrainz clients), set by handle()
_cache = {}          # url -> (t, info)

# format words: what the item physically is -> (label, kind)
FORMATS = [
    (r"\b(?:4k|uhd)\b", "4K UHD", "movies"), (r"blu[\s-]?ray", "Blu-ray", "movies"), (r"\bdvd\b", "DVD", "movies"), (r"\bvhs\b", "VHS", "movies"),
    (r"reel[\s-]?to[\s-]?reel|\br2r\b|\b(?:3[¾.]75|7[½.]5|15)\s*ips\b", "Reel", "music"), (r"\bsacd\b|super audio cd", "SACD", "music"),
    (r"cassette|\bmc\b|audio tape|\btape\b", "Cassette", "music"), (r"vinyl|\blp\b|\b2lp\b|\b12\"|\b7\"|record\b|\b45 rpm|\b33 rpm", "Vinyl", "music"),
    (r"audio cd|\bcd\b|compact disc", "CD", "music"), (r"audible|audiobook|audio book", "Audiobook", "audiobooks"),
    (r"kindle|paperback|hardcover|hardback|\bbook\b", "Book", "books"),
    (r"nintendo wii u|\bwii u\b", "Wii U", "games"), (r"\bwii\b", "Wii", "games"), (r"gamecube", "GameCube", "games"), (r"switch", "Switch", "games"),
    (r"playstation 5|\bps5\b", "PS5", "games"), (r"playstation 4|\bps4\b", "PS4", "games"), (r"playstation 3|\bps3\b", "PS3", "games"),
    (r"playstation 2|\bps2\b", "PS2", "games"), (r"\bpsp\b", "PSP", "games"), (r"xbox series", "Xbox Series", "games"), (r"xbox one", "Xbox One", "games"),
    (r"xbox 360", "Xbox 360", "games"), (r"\bxbox\b", "Xbox", "games"), (r"\bpc\b|windows", "PC", "games"),
]
DEPT = [(r"cds? (?:&|and) vinyl|music|musik|musique|música", "music"), (r"movies|dvd|blu-ray|film|video", "movies"),
        (r"video ?games|games|spiele|jeux", "games"), (r"kindle|books|bücher|livres", "books"), (r"audible", "audiobooks")]
# edition / packaging words that only get in the way of a Soulseek or torrent search
JUNK = (r"remaster(?:ed)?|deluxe|expanded|edition|anniversary|reissue|re-issue|limited|import|explicit|clean|bonus tracks?|"
        r"\d+\s?(?:g|gram|gr)\b|180|heavyweight|colou?red|color|vinyl|\blp\b|\d?lp\b|cd|audio cd|sacd|digipak|digipack|jewel ?case|"
        r"blu-?ray|dvd|4k|uhd|vhs|region \w+|ntsc|pal|steelbook|box ?set|special|collector'?s|new|sealed|brand new|original|"
        r"\bmc\b|cassette|tape|reel(?:[\s-]to[\s-]reel)?|r2r|\d+(?:[.,]\d+)?\s?ips|stereo|mono|mint|nm|vg\+?|ex\b|free shipping|uk|us|eu|ger|german|japan(?:ese)?|obi|"
        r"(?:1st|first|2nd|orig(?:inal)?|early|og)\s+(?:press(?:ing)?|issue)|press(?:ing)?|complete|cib|boxed|with manual|tested|working|excellent|very good|near mint|rare|vintage|lot|bundle|used|ex\+?|g\+")


def _get(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html,application/xhtml+xml",
                                               "Accept-Language": "en-US,en;q=0.9", "Accept-Encoding": "gzip"})
    r = urllib.request.urlopen(req, timeout=timeout)
    b = r.read(4_000_000)
    if r.headers.get("Content-Encoding") == "gzip":
        b = gzip.decompress(b)
    return r.geturl(), b.decode("utf-8", "replace")


def _txt(s):
    s = re.sub(r"<script.*?</script>|<style.*?</style>", " ", s or "", flags=re.S)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s))).replace("‎", "").replace("‏", "").strip(" : ")


def _meta(t, prop):
    m = re.search(r'<meta[^>]+(?:property|name)="%s"[^>]+content="([^"]*)"' % re.escape(prop), t) or \
        re.search(r'<meta[^>]+content="([^"]*)"[^>]+(?:property|name)="%s"' % re.escape(prop), t)
    return html.unescape(m.group(1)).strip() if m else ""


def _fmt_of(s):
    for rx, label, kind in FORMATS:
        if re.search(rx, s or "", re.I):
            return label, kind
    return "", ""


def _slug(path):
    """/Miles-Davis-Bitches-Brew/dp/B000… -> 'Miles Davis Bitches Brew'  ·  /itm/Bitches-Brew-Vinyl/1234 -> 'Bitches Brew Vinyl'"""
    parts = [p for p in urllib.parse.unquote(path).split("/") if p]
    for i, p in enumerate(parts):
        if p in ("dp", "gp", "itm") or re.fullmatch(r"[A-Z0-9]{10}|\d{9,}", p):
            cand = parts[i - 1] if p != "itm" and i else (parts[i + 1] if p == "itm" and i + 1 < len(parts) and not parts[i + 1].isdigit() else "")
            if cand and "-" in cand and not re.fullmatch(r"[A-Z0-9]{10}", cand):
                return re.sub(r"[-_]+", " ", cand).strip()
    return ""


def _amazon(url, t):
    o = {"shop": "Amazon"}
    m = re.search(r'id="(?:productTitle|title)"[^>]*>(.*?)</(?:span|h1)>', t, re.S)
    o["raw"] = _txt(m.group(1)) if m else ""
    by = re.search(r'id="bylineInfo"[^>]*>(.*?)</div>', t, re.S)
    if by:
        b = _txt(by.group(1))
        names = re.findall(r"([^,()]+?)\s*\((?:Artist|Author|Performer|Composer|Actor|Director|Narrator|Komponist|Künstler|Interprète)", b)
        b = ", ".join(n.strip() for n in names) if names else re.sub(r"^(?:Visit the|Besuche den|Brand:|Marke:)\s*|\s*(?:Store|Shop)$", "", b).strip()
        if b and len(b) < 120 and not re.search(r"format|stars?|ratings", b, re.I):
            o["artist"] = b
    det = {}
    for k, v in re.findall(r"<t[hd][^>]*>\s*([^<]{2,40}?)\s*</t[hd]>\s*<td[^>]*>(.*?)</td>", t, re.S):           # tech-spec table (mobile)
        det[_txt(k).lower()] = _txt(v)
    for k, v in re.findall(r'<span class="a-text-bold">\s*(.*?)</span>\s*<span[^>]*>(.*?)</span>', t, re.S):     # detail bullets (desktop)
        k = _txt(k).rstrip(" :‏‎").lower()
        if 1 < len(k) < 40:
            det.setdefault(k, _txt(v))
    sw = re.search(r'id="tmmSwatches"[^>]*>(.*?)</(?:span|a|ul)>', t, re.S)
    swf = _txt(sw.group(1))[:40] if sw else ""
    sel = re.search(r'swatchElement selected.{0,1500}?<span[^>]*>\s*([^<]{2,40}?)\s*</span>', t, re.S)
    o["format_text"] = " ".join(x for x in (_txt(sel.group(1)) if sel else "", swf, det.get("format", ""), det.get("binding", ""), det.get("platform", "")) if x)
    o["year"] = (re.search(r"(?:19|20)\d\d", det.get("original release date", "") or det.get("release date", "") or det.get("date first available", "")) or [""])[0]
    o["label"] = det.get("label", "") or det.get("publisher", "")
    o["platform"] = det.get("platform", "")
    o["discs"] = det.get("number of discs", "")
    o["code"] = det.get("asin", "") or (re.search(r"/(?:dp|gp/product|gp/aw/d|d)/([A-Z0-9]{10})", url) or [None, ""])[1]
    o["ean"] = det.get("ean", "") or det.get("upc", "")
    tt = re.search(r"<title>(.*?)</title>", t, re.S)
    o["dept"] = _txt(tt.group(1)).split(":")[-1] if tt else ""
    o["image"] = (re.search(r'"(?:hiRes|large)":"(https://[^"]+\.jpg)"', t) or re.search(r'id="(?:landingImage|main-image)"[^>]+src="(https://[^"]+)"', t) or [None, ""])[1]
    return o


def _ebay(url, t):
    o = {"shop": "eBay"}
    m = re.search(r'class="x-item-title__mainTitle"[^>]*>(.*?)</h1>', t, re.S)
    o["raw"] = _txt(m.group(1)) if m else re.sub(r"\s*\|\s*eBay.*$", "", _meta(t, "og:title"))
    spec = {}
    for k, v in re.findall(r'class="ux-labels-values__labels[^"]*".*?<span[^>]*>(.*?)</span>.*?class="ux-labels-values__values[^"]*".*?<span[^>]*>(.*?)</span>', t, re.S):
        spec[_txt(k).rstrip(":").lower()] = _txt(v)
    o["artist"] = spec.get("artist", "") or spec.get("author", "") or spec.get("band", "")
    o["title"] = spec.get("release title", "") or spec.get("album name", "") or spec.get("game name", "") or spec.get("movie/tv title", "") or spec.get("book title", "")
    o["format_text"] = " ".join(x for x in (spec.get("format", ""), spec.get("record size", ""), spec.get("speed", ""), spec.get("platform", ""), spec.get("type", "")) if x)
    o["year"] = (re.search(r"(?:19|20)\d\d", spec.get("release year", "") or spec.get("year", "") or spec.get("release date", "")) or [""])[0]
    o["label"] = spec.get("record label", "") or spec.get("publisher", "") or spec.get("studio", "")
    o["catno"] = spec.get("catalog number", "") or spec.get("catalogue number", "")
    o["platform"] = spec.get("platform", "")
    o["ean"] = spec.get("upc", "") or spec.get("ean", "")
    o["code"] = (re.search(r"/itm/(?:[^/]+/)?(\d{9,})", url) or [None, ""])[1]
    o["dept"] = spec.get("genre", "")
    o["image"] = _meta(t, "og:image")
    return o


COUNTRY = [(r"\bUK\b|England|British", "UK"), (r"\bUSA?\b|American", "US"), (r"German|Germany|\bGER\b|\bDE\b", "Germany"), (r"Japan", "Japan"),
           (r"\bFrance|French\b", "France"), (r"Ital(?:y|ian)", "Italy"), (r"Holland|Dutch|Netherlands", "Netherlands"), (r"Romania|Electrecord", "Romania"),
           (r"Canad", "Canada"), (r"Austral", "Australia"), (r"Spain|Spanish", "Spain"), (r"Sweden|Swedish", "Sweden")]
LABELS = (r"Columbia|CBS|Blue Note|Verve|Impulse!?|ECM|Atlantic|Atco|Capitol|EMI|Decca|London|RCA(?: Victor)?|Philips|Polydor|Electrecord|"
          r"Warner(?: Bros\.?)?|Sony|Epic|Island|Motown|Prestige|Riverside|Contemporary|Mercury|A&M|Virgin|Parlophone|Elektra|Reprise|"
          r"Geffen|MCA|Chess|Stax|Deutsche Grammophon|DG|Harvest|Vertigo|Chrysalis|Apple|Fontana|Pablo|Argo|Bethlehem|Savoy|Mobile Fidelity|MFSL")
CATNO = re.compile(r"\b(?:(%s)\s+)?([A-Z]{1,6}[\s-]?\d{3,6}(?:[\s/-]\d{1,4})?)\b" % LABELS)
PLATFORM_WORDS = r"nintendo\s+wii\s*u|nintendo\s+wii|nintendo\s+switch|nintendo\s+gamecube|wii\s*u|wii|switch|gamecube|ngc|playstation\s*\d?|ps[1-5p]|psv(?:ita)?|xbox(?:\s+(?:one|360|series\s+[xs]))?|pc(?:\s+dvd)?|windows"


def clean_title(s):
    s = re.sub(r"\[[^\]]*\]|\{[^}]*\}", " ", s or "")
    s = re.sub(r"\(([^)]*)\)", lambda m: " " if re.search(JUNK, m.group(1), re.I) or len(m.group(1)) > 40 else m.group(0), s)
    s = re.sub(r"\s[-–|/]\s(?:%s)(?:\s.*)?$" % JUNK, " ", s, flags=re.I)
    s = re.sub(r"\b(?:%s)\b" % JUNK, " ", s, flags=re.I) if len(s.split()) > 3 else s
    return re.sub(r"\s+", " ", re.sub(r"[,;:\-–|/]+\s*$", "", s.strip())).strip(" -–,")


def _split_artist(raw):
    """eBay titles are 'Artist - Album …' or 'Artist Album …'"""
    m = re.match(r"(.{2,60}?)\s+[-–]\s+(.+)", raw)
    return (m.group(1).strip(), m.group(2).strip()) if m else ("", raw)


def queries(o):
    """most exact first, loosest last; each one is a different way of asking"""
    t, a, kind, fmt = o.get("title", ""), o.get("artist", ""), o.get("kind", ""), o.get("format", "")
    base = re.split(r"\s*[:(]\s*|\s+[-–]\s+", t)[0].strip() if t else ""
    fw = {"Vinyl": "vinyl", "Cassette": "cassette", "Reel": "reel", "SACD": "sacd"}.get(fmt, "")
    q = []
    if kind == "games":
        q += [f"{t} {o.get('platform') or fmt}", t, base, f"{base} {fmt}"]
    elif kind in ("movies", "tv"):
        q += [f"{t} {o.get('year', '')}", t, base, f"{t} {fmt}" if fmt in ("4K UHD", "Blu-ray", "VHS") else ""]
    else:
        q += [f"{a} {t}", f"{a} {t} {fw}" if fw else "", f"{a} {base}" if base != t else "", t, f"{t} {a}" if a else "", o.get("catno", "")]
    q.append(o.get("raw_clean", ""))
    out, seen = [], set()
    for x in q:
        x = re.sub(r"\s+", " ", x or "").strip()
        k = x.lower()
        if len(x) > 1 and k not in seen:
            seen.add(k); out.append(x)
    return out[:7]


# ---------------------------------------------------------------- the exact album: Discogs release + its cover
def _dc_name(n):
    return S.clean_artist(n) if S else re.sub(r"\s*\(\d+\)|\*", "", n or "").strip()


def _from_discogs_release(d, kind="release"):
    names = []
    for a in d.get("artists", []):
        n = _dc_name(a.get("name")).split(" = ")[0].strip()
        if n and n.lower() not in [x.lower() for x in names]:
            names.append(n)
    arts = " & ".join(names)
    fm = d.get("formats") or []
    ftxt = " ".join(" ".join([f.get("name", "")] + (f.get("descriptions") or [])) for f in fm)
    lab = (d.get("labels") or [{}])[0]
    bc = next((i.get("value") for i in d.get("identifiers", []) if i.get("type") == "Barcode"), "")
    return {"artist": arts, "title": (d.get("title") or "").split(" = ")[0].strip(), "year": str(d.get("year") or "") if d.get("year") else "", "format_text": ftxt,
            "label": _dc_name(lab.get("name", "")), "catno": lab.get("catno", "") if lab.get("catno") not in ("none", "None") else "",
            "country": d.get("country", ""), "ean": re.sub(r"\D", "", bc or ""),
            "discogs": d.get("uri") or "", "discogs_id": f"{kind}/{d.get('id')}",
            "image": next((i.get("uri") for i in d.get("images", []) if i.get("type") == "primary" and i.get("uri")), "") or
                     next((i.get("uri") for i in d.get("images", []) if i.get("uri")), "")}


def _discogs_link(url):
    m = re.search(r"discogs\.com/(?:[a-z]{2}/)?(?:[^/]+/)?(release|master)/(\d+)", url)
    if not m or not S:
        return None
    kind, rid = m.group(1), m.group(2)
    d = S.cached(f"d{kind}{rid}", lambda: S.discogs.get(f"https://api.discogs.com/{kind}s/{rid}")) or {}
    if not d:
        return None
    o = _from_discogs_release(d, kind)
    o.update(shop="Discogs", raw=f"{o['artist']} - {o['title']}", exact=True, match="this exact release" if kind == "release" else "this album (all versions)")
    return o


def _n(s):
    return S.norm(s) if S else re.sub(r"\W+", " ", (s or "").lower()).strip()


def _discogs_find(o):
    """Amazon / eBay item -> the exact Discogs release: barcode first, then catalogue number, then artist + title (+ format)"""
    if not S:
        return None
    a, t = o.get("artist", ""), o.get("title", "")
    tries = []
    if o.get("ean") and re.fullmatch(r"\d{8,14}", re.sub(r"\D", "", o["ean"])):
        tries.append(("barcode", {"type": "release", "barcode": re.sub(r"\D", "", o["ean"])}))
    if o.get("catno"):
        tries.append(("catalogue number", {"type": "release", "catno": o["catno"], **({"artist": a} if a else {})}))
    fw = {"Vinyl": "Vinyl", "Cassette": "Cassette", "CD": "CD", "Reel": "Reel-To-Reel", "SACD": "SACD"}.get(o.get("format", ""))
    if a and t:
        if fw:
            tries.append(("artist, title and format", {"type": "release", "artist": a, "release_title": t, "format": fw}))
        tries.append(("artist and title", {"type": "master", "artist": a, "release_title": t}))
    elif o.get("raw_clean") or t:
        qq = (o.get("raw_clean") or t)[:120]
        if fw:
            tries.append(("title and format", {"type": "release", "q": qq, "format": fw}))
        tries.append(("title", {"type": "master", "q": qq}))
    raw = o.get("raw", "")
    want_c = next((c for rx, c in COUNTRY if re.search(rx, raw)), "")
    first = re.search(r"\b(?:1st|first|orig(?:inal)?|og)\b", raw, re.I)
    def score(r):
        x = 0
        if o.get("year") and str(r.get("year")) == str(o["year"]): x += 3
        if o.get("label") and any(_n(o["label"]).split(" ")[0] in _n(l) for l in r.get("label") or []): x += 2
        if want_c and r.get("country") == want_c: x += 2
        if fw and fw in (r.get("format") or []): x += 1
        if o.get("catno") and _n(o["catno"]).replace(" ", "") == _n(r.get("catno")).replace(" ", ""): x += 1
        return x
    for how, params in tries:
        params["per_page"] = 25
        res = (S.dq(params) or {}).get("results", [])
        good = []
        for r in res:
            ra, _, rt = (r.get("title") or "").partition(" - ")
            rt = rt.split(" = ")[0]
            both = _n(_dc_name(ra).split(" = ")[0] + " " + rt)
            ok_t = not t or how in ("barcode",) or S.ratio(_n(rt), _n(t)) >= 0.85 or _n(rt) == _n(t) or (not a and (S.ratio(both, _n(t)) >= 0.85 or both in _n(t)))
            ok_a = not a or S.ratio(_n(_dc_name(ra).split(" = ")[0]), _n(a)) >= 0.6
            if ok_t and ok_a:
                good.append(r)
        if not good:
            continue
        good.sort(key=lambda r: (-score(r), int(r.get("year") or 9999) if first else 0))
        r = good[0]
        if params["type"] == "master":           # no such pressing on Discogs: the album itself (names, year, cover), not a random version
            mid = r.get("master_id") or r.get("id")
            d = S.cached(f"dmmaster{mid}", lambda: S.discogs.get(f"https://api.discogs.com/masters/{mid}")) or {}
            x = _from_discogs_release(d, "master") if d else {"title": (r.get("title") or "").partition(" - ")[2], "artist": _dc_name((r.get("title") or "").partition(" - ")[0]), "year": str(r.get("year") or "")}
            x.pop("year", None) if o.get("year") else None
            x["match"], x["exact"] = "album found — this exact pressing isn't on Discogs", False
            return x
        d = S.discogs_release(r["id"]) or {}
        x = _from_discogs_release(d) if d else {"title": (r.get("title") or "").partition(" - ")[2], "artist": _dc_name((r.get("title") or "").partition(" - ")[0]),
                                               "year": str(r.get("year") or ""), "catno": r.get("catno", ""), "discogs": "https://www.discogs.com" + (r.get("uri") or "")}
        x["match"] = f"found by {how}"
        x["exact"] = how in ("barcode", "catalogue number", "artist, title and format", "title and format")
        return x
    return None


def _cover(o):
    """Cover Art Archive for the exact release (MusicBrainz by barcode / catalogue number), else the official cover (Deezer)."""
    if not S:
        return "", ""
    q = []
    if o.get("ean"):
        q.append("barcode:" + re.sub(r"\D", "", o["ean"]))
    if o.get("catno") and o.get("artist"):
        q.append(f'catno:"{o["catno"]}" AND artist:"{o["artist"]}"')
    if o.get("artist") and o.get("title"):
        q.append(f'release:"{o["title"]}" AND artist:"{o["artist"]}"' + (f' AND date:{o["year"]}' if o.get("year") else ""))
    for x in q:
        d = S.cached("mbr" + x, lambda: S.mb.get("https://musicbrainz.org/ws/2/release/?" + urllib.parse.urlencode({"query": x, "limit": 5, "fmt": "json"}))) or {}
        for r in d.get("releases", []):
            if int(r.get("score") or 0) < 90:
                continue
            if (r.get("cover-art-archive") or {}).get("front") is False:
                continue
            u = f"https://coverartarchive.org/release/{r['id']}/front-500"
            try:
                req = urllib.request.Request(u, method="HEAD", headers={"User-Agent": "MediaHub/1.0"})
                urllib.request.urlopen(req, timeout=10)
                return u, "Cover Art Archive"
            except Exception:
                continue
    try:
        import music
        u = music.cover({"a": o.get("artist", ""), "t": o.get("title", "")})
        if u:
            return u, "official cover"
    except Exception:
        pass
    return "", ""


def info(text):
    text = str(text or "").strip()
    m = LINK.search(text)
    if not m:
        return 400, {"error": "Not an Amazon or eBay link"}
    url = m.group(0).rstrip(").,]>\"'")
    shared = re.sub(r"\s+", " ", LINK.sub(" ", text)).strip()
    shared = re.sub(r"^(?:check out this (?:listing|deal|item|product)(?: on (?:ebay|amazon))?|i found this on (?:ebay|amazon)|look at this)[:!\s-]*|\s*(?:on|via) (?:ebay|amazon)\S*$", "", shared, flags=re.I).strip(" :-\"'")
    hit = _cache.get(text)
    if hit and time.time() - hit[0] < 3600:
        return 200, hit[1]
    shop = "eBay" if re.search(r"ebay", url, re.I) else "Discogs" if re.search(r"discogs", url, re.I) else "Amazon"
    o, err = {"shop": shop}, ""
    if shop == "Discogs":
        d = _discogs_link(url)
        if not d:
            return 422, {"error": "Discogs didn't answer — try again in a minute", "shop": shop}
        d["format"], d["kind"] = _fmt_of(d.get("format_text", ""))[0] or "", "music"
        d["queries"] = queries(d)
        d["cover"], d["cover_src"] = _cover(d)
        d["url"] = url
        out = {k: v for k, v in d.items() if v and k != "format_text"}
        _cache[text] = (time.time(), out)
        return 200, out
    try:
        final, t = _get(url)
        if shop == "Amazon":
            a = re.search(r"/(?:dp|gp/product|gp/aw/d|d)/([A-Z0-9]{10})", final)
            if a and "/dp/" not in final:             # short link resolved somewhere odd: fetch the plain product page
                host = urllib.parse.urlsplit(final).netloc or "www.amazon.com"
                final, t = _get(f"https://{host}/dp/{a.group(1)}")
            o = _amazon(final, t)
            if not o.get("raw") and re.search(r"captcha|robot", t, re.I):
                err = "Amazon asked for a captcha"
        else:
            o = _ebay(final, t)
        url = final
    except Exception as e:
        err = f"{shop} didn't answer ({getattr(e, 'code', '') or type(e).__name__})"
    raw = o.get("raw") or shared or _slug(urllib.parse.urlsplit(url).path)
    if not raw:
        return 422, {"error": (err + " — " if err else "") + f"couldn't read the {shop} listing. Paste the item's name instead.", "shop": shop}
    o["raw"] = raw
    if not o.get("artist") and shop == "eBay" and not o.get("title"):
        o["artist"], rest = _split_artist(raw)
        o["title"] = rest
    title = o.get("title") or raw
    if o.get("artist") and title.lower().startswith(o["artist"].lower()):
        title = title[len(o["artist"]):].lstrip(" -–:")
    t2 = clean_title(title)
    if not t2:                                # the byline was the title itself ("Dragon Master [VHS]")
        title, t2 = raw, clean_title(raw)
        if o.get("artist") and o["artist"].lower() in raw.lower():
            o.pop("artist", None)
    cm = CATNO.search(title) or CATNO.search(raw)
    if cm and not re.fullmatch(r"(?:19|20)\d\d", cm.group(2)) and not re.fullmatch(r"[A-Z]{1,6}", cm.group(2)):
        o.setdefault("catno", cm.group(2)); o["label"] = o.get("label") or (cm.group(1) or "")
        t2 = re.sub(r"\s+", " ", t2.replace(cm.group(0), " ").replace(cm.group(2), " ")).strip(" -–,")
    ym = re.search(r"(?<![\d-])((?:19[3-9]|20[0-3])\d)(?![\d-])", t2)
    if ym and len(t2.split()) > 2:
        o["year"] = o.get("year") or ym.group(1)
        t2 = re.sub(r"\s+", " ", re.sub(r"[\(\[]?\b%s\b[\)\]]?" % ym.group(1), " ", t2)).strip(" -–,")
    o["title"] = t2 or title
    o["raw_clean"] = clean_title(raw)
    fmt, kind = _fmt_of(o.get("format_text", "")) if o.get("format_text") else ("", "")
    if not fmt:
        fmt, kind = _fmt_of(raw)
    if not kind:
        for rx, k in DEPT:
            if re.search(rx, o.get("dept", ""), re.I):
                kind = k; break
    o["format"], o["kind"] = fmt, kind or "music"
    if o["kind"] == "games":
        o["platform"] = o.get("platform") or fmt
        o["title"] = re.sub(r"\s+", " ", re.sub(r"(?:\s*[-–(\[]\s*)?\b(?:%s)\b[)\]]?" % PLATFORM_WORDS, " ", o["title"], flags=re.I)).strip(" -–,") or o["title"]
    if o["kind"] in ("movies", "games"):
        o.pop("artist", None) if o.get("artist") and re.search(r"visit|store|brand", o.get("artist", ""), re.I) else None
    shop_artist, shop_title = o.get("artist", ""), o.get("title", "")
    if o["kind"] == "music":                 # the exact album on Discogs: canonical artist/title/year/catno + its cover
        try:
            x = _discogs_find(o)
        except Exception:
            x = None
        if x:
            for k in ("artist", "title", "year", "label", "catno", "country", "discogs", "discogs_id", "match", "exact"):
                if x.get(k) not in (None, ""):
                    o[k] = x[k]
            if x.get("ean") and not o.get("ean"):
                o["ean"] = x["ean"]
            if not o.get("format") and x.get("format_text"):
                o["format"] = _fmt_of(x["format_text"])[0]
        try:
            o["cover"], o["cover_src"] = _cover(o)
        except Exception:
            pass
    o["queries"] = queries(o)
    if shop_artist and _n(shop_artist) != _n(o.get("artist", "")):          # the shop's spelling too ("Dave Brubeck" vs "The Dave Brubeck Quartet")
        o["queries"].insert(1, f"{shop_artist} {o.get('title') or shop_title}")
    o["url"] = url
    if err:
        o["note"] = err + " — used the title from the link"
    keep = ("shop", "raw", "title", "artist", "format", "kind", "year", "label", "catno", "platform", "code", "ean", "image", "queries", "url", "note", "discs",
            "country", "discogs", "match", "exact", "cover", "cover_src")
    out = {k: o[k] for k in keep if o.get(k)}
    _cache[text] = (time.time(), out)
    if len(_cache) > 200:
        _cache.pop(next(iter(_cache)))
    return 200, out


def handle(qs, server=None):
    global S
    S = server or S
    return info(qs.get("u", ""))
