"""Wii games section (GameTDB catalog + covers).
Catalog + covers from GameTDB (wiitdb.zip, ~10k titles, refreshed monthly; covers art.gametdb.com).
  GET /api/x/wii/list           games already in GAMES_DIR (folders with "Wii" in the name), matched to the catalog, with cover ids
  GET /api/x/wii/search?q=...   catalog search (title words), flags the ones already downloaded
  GET /api/x/wii/cover?id=RSPE01  302 -> GameTDB cover
Downloading a game = the normal Smart Search (category Games) from the "Find" button."""
import json, os, re, time, urllib.request, zipfile, io
import xml.etree.ElementTree as ET

E = None
DATA = os.environ.get("DATA_DIR", "/data")
IDX = os.path.join(DATA, "wii-index.json")
GAMES_ROOT = os.environ.get("GAMES_DIR", "/media/Games")
EXT = (".7z", ".zip", ".iso", ".wbfs", ".rvz", ".wad", ".ciso", ".nkit.iso")
_DB = None
_DBS = {}
PLAT = {   # key: (zip, xml, cover folder, ext, region-letter position or region map)
    "wii": ("wiitdb.zip", "wiitdb.xml", "wii", "png"), "wiiu": ("wiiutdb.zip", "wiiutdb.xml", "wiiu", "png"),
    "ps3": ("ps3tdb.zip", "ps3tdb.xml", "ps3", "jpg"), "3ds": ("3dstdb.zip", "3dstdb.xml", "3ds", "jpg"),
    "switch": ("switchtdb.zip", "switchtdb.xml", "switch", "jpg"),
}
SUB2PLAT = {"1030": ["wii"], "1130": ["switch", "wiiu"], "1080": ["ps3"], "1110": ["3ds"]}


def bind(engine):
    global E
    E = engine


def norm(s):
    s = (s or "").lower().replace("&", "and")
    s = re.sub(r"\(.*?\)|\[.*?\]", " ", s)
    s = re.sub(r"^(the|a|an)\s+|,\s*(the|a|an)\b", " ", s.strip())
    return re.sub(r"[^a-z0-9]+", "", s)


def db():
    global _DB
    if _DB is not None:
        return _DB
    try:
        d = json.load(open(IDX))
        if time.time() - d.get("t", 0) < 30 * 86400:
            _DB = d["games"]; return _DB
    except Exception:
        d = None
    try:
        raw = urllib.request.urlopen(urllib.request.Request("https://www.gametdb.com/wiitdb.zip", headers={"User-Agent": "SmartSearch/1.0"}), timeout=90).read()
        root = ET.fromstring(zipfile.ZipFile(io.BytesIO(raw)).read("wiitdb.xml"))
        games = []
        for g in root.iter("game"):
            i = g.findtext("id"); reg = g.findtext("region") or ""
            t = next((l.findtext("title") for l in g.findall("locale") if l.get("lang") == "EN"), None) or g.get("name") or ""
            if i and t:
                games.append({"id": i, "region": reg, "title": t.replace("\n", " "), "n": norm(t), "year": (g.find("date") is not None and g.find("date").get("year")) or ""})
        json.dump({"t": time.time(), "games": games}, open(IDX, "w"), ensure_ascii=False)
        _DB = games
    except Exception as e:
        print("wii catalog failed", e, flush=True)
        _DB = d["games"] if d else []
    return _DB


REG_FOLDER = {"E": "US", "P": "EN", "J": "JA", "K": "KO", "W": "ZH", "X": "EN", "Y": "EN", "Z": "EN", "D": "DE", "F": "FR", "S": "ES", "I": "IT", "H": "NL", "U": "AU"}


def cover_url(gid):
    return f"https://art.gametdb.com/wii/cover/{REG_FOLDER.get(gid[3:4], 'US')}/{gid}.png"


def files():
    out = []
    try:
        for d in os.listdir(GAMES_ROOT):
            if "wii" not in d.lower():
                continue
            for r, _, fs in os.walk(os.path.join(GAMES_ROOT, d)):
                for f in fs:
                    if f.lower().endswith(EXT):
                        out.append((f, os.path.getsize(os.path.join(r, f)), os.path.join(r, f)))
    except Exception:
        pass
    return out


def match(fname, pool):
    base = re.sub(r"_\d{10,}", "", fname.rsplit(".", 1)[0])
    n = norm(base); usa = "(usa" in base.lower(); eur = "(europe" in base.lower()
    c = [g for g in pool if g["n"] == n]
    if not c:
        c = [g for g in pool if n and (g["n"].startswith(n) or n.startswith(g["n"])) and len(g["n"]) >= 6]
    if not c:
        return None
    pref = "NTSC-U" if usa else "PAL" if eur else None
    c.sort(key=lambda g: (g["region"] != pref, g["id"][3:4] not in "EP"))
    return c[0]


def library():
    pool = db(); seen, out = set(), []
    for f, size, path in sorted(files(), key=lambda x: x[0].lower()):
        key = norm(re.sub(r"_\d{10,}", "", f.rsplit(".", 1)[0]))
        if key in seen:
            continue                                   # duplicate download of the same game
        seen.add(key)
        g = match(f, pool)
        out.append({"file": f, "size": size, "title": (g or {}).get("title") or re.sub(r"\s*\(.*", "", f.rsplit(".", 1)[0]),
                    "id": (g or {}).get("id"), "region": (g or {}).get("region")})
    return out


def search(q):
    words = [w for w in re.findall(r"[a-z0-9]+", q.lower()) if w not in ("wii", "the")]
    if not words:
        return []
    have = {norm(re.sub(r"_\d{10,}", "", f.rsplit(".", 1)[0])) for f, _, _ in files()}
    res, seen = [], set()
    for g in db():
        t = g["title"].lower()
        if all(w in t for w in words):
            k = (g["n"], g["region"])
            if k in seen:
                continue
            seen.add(k)
            res.append({"id": g["id"], "title": g["title"], "region": g["region"], "year": g.get("year"), "have": g["n"] in have})
    res.sort(key=lambda r: (r["region"] not in ("NTSC-U", "PAL"), len(r["title"]), r["region"] != "NTSC-U", r["title"]))
    return res[:60]


def browse():
    """no search word: the catalog's newest US titles (one per game), downloaded ones first"""
    have = {norm(re.sub(r"_\d{10,}", "", f.rsplit(".", 1)[0])) for f, _, _ in files()}
    seen, res = set(), []
    for g in sorted(db(), key=lambda g: (g.get("year") or "0"), reverse=True):
        if g["region"] != "NTSC-U" or g["n"] in seen:
            continue
        seen.add(g["n"]); res.append({"id": g["id"], "title": g["title"], "region": g["region"], "year": g.get("year"), "have": g["n"] in have})
        if len(res) >= 60:
            break
    return res


def pdb(plat):
    """catalog of one platform (GameTDB), cached 30 days in /data/gtdb-<plat>.json"""
    if plat in _DBS:
        return _DBS[plat]
    f = os.path.join(DATA, f"gtdb-{plat}.json")
    try:
        d = json.load(open(f))
        if time.time() - d.get("t", 0) < 30 * 86400:
            _DBS[plat] = d["games"]; return _DBS[plat]
    except Exception:
        d = None
    z, xmln = PLAT[plat][0], PLAT[plat][1]
    try:
        raw = urllib.request.urlopen(urllib.request.Request("https://www.gametdb.com/" + z, headers={"User-Agent": "SmartSearch/1.0"}), timeout=120).read()
        root = ET.fromstring(zipfile.ZipFile(io.BytesIO(raw)).read(xmln)); games = []
        for g in root.iter("game"):
            i = g.findtext("id"); reg = g.findtext("region") or ""
            t = next((l.findtext("title") for l in g.findall("locale") if l.get("lang") == "EN"), None) or g.get("name") or ""
            if not (i and t):
                continue
            dt = g.find("date"); gen = (g.findtext("genre") or "").split(",")
            games.append({"id": i, "region": reg, "title": t.replace("\n", " "), "n": norm(t), "year": (dt.get("year") if dt is not None else "") or "",
                          "genre": [x.strip().title() for x in gen if x.strip() and x.strip() not in ("demo", "sampler", "software")][:2], "type": g.findtext("type") or ""})
        json.dump({"t": time.time(), "games": games}, open(f, "w"), ensure_ascii=False)
        _DBS[plat] = games
    except Exception as e:
        print("gtdb failed", plat, e, flush=True)
        _DBS[plat] = d["games"] if d else []
    return _DBS[plat]


def pcover(plat, g):
    folder, ext = PLAT[plat][2], PLAT[plat][3]
    gid = g["id"] if isinstance(g, dict) else g
    reg = (g.get("region") if isinstance(g, dict) else "") or ""
    if plat in ("ps3", "switch"):
        r = "US" if reg in ("NTSC-U", "USA") else "JA" if reg in ("NTSC-J", "JPN") else "EN"
    else:
        r = REG_FOLDER.get(gid[3:4], "US")
    return f"https://art.gametdb.com/{folder}/cover/{r}/{gid}.{ext}"


def retail(plat, g):
    if plat == "wii":
        return g["id"][:1] in "RS" and g["region"] in ("NTSC-U", "PAL") and (g.get("year") or "0") <= "2014"
    if plat == "ps3":
        return g["region"] in ("NTSC-U", "PAL") and g["id"][:2] in ("BL", "BC", "NP") 
    return g["region"] in ("NTSC-U", "PAL", "USA", "EUR")


def shelves(plats, per=18):
    """genre -> newest retail titles (one per game, US first); the library first; for the Games browse tabs"""
    out = {}
    for plat in plats:
        seen = set()
        for g in sorted(pdb(plat), key=lambda g: ((g["region"] in ("NTSC-U", "USA")), g.get("year") or "0"), reverse=True):
            if not retail(plat, g) or g["n"] in seen or not g["genre"]:
                continue
            seen.add(g["n"])
            for gen in g["genre"][:1]:
                row = out.setdefault(gen, [])
                if len(row) < per:
                    row.append({"id": g["id"], "plat": plat, "title": g["title"], "year": g.get("year"), "region": g["region"], "cover": pcover(plat, g)})
    order = sorted(out, key=lambda k: -len(out[k]))
    return [{"genre": k, "games": out[k]} for k in order if len(out[k]) >= 3][:14]


def genre_all(plats, genre, limit=120):
    res = []
    for plat in plats:
        seen = set()
        for g in sorted(pdb(plat), key=lambda g: ((g["region"] in ("NTSC-U", "USA")), g.get("year") or "0"), reverse=True):
            if retail(plat, g) and g["n"] not in seen and genre.lower() in [x.lower() for x in g["genre"]]:
                seen.add(g["n"]); res.append({"id": g["id"], "plat": plat, "title": g["title"], "year": g.get("year"), "region": g["region"], "cover": pcover(plat, g)})
    return res[:limit]


def psearch(plats, q):
    words = [w for w in re.findall(r"[a-z0-9]+", q.lower()) if w not in ("the",)]
    res, seen = [], set()
    for plat in plats:
        for g in pdb(plat):
            if words and all(w in g["title"].lower() for w in words) and (plat, g["n"]) not in seen and retail(plat, g):
                seen.add((plat, g["n"])); res.append({"id": g["id"], "plat": plat, "title": g["title"], "year": g.get("year"), "region": g["region"], "cover": pcover(plat, g)})
    res.sort(key=lambda r: (len(r["title"]), r["region"] not in ("NTSC-U", "USA")))
    return res[:60]


def handle_get(path, qs):
    if path.startswith("g/"):                                   # generic: g/shelves|genre|search?sub=1030
        plats = SUB2PLAT.get(qs.get("sub") or "1030", ["wii"]); cmd = path[2:]
        if cmd == "shelves":
            return 200, {"shelves": shelves(plats)}
        if cmd == "genre":
            return 200, {"results": genre_all(plats, qs.get("g") or "")}
        if cmd == "search":
            return 200, {"results": psearch(plats, qs.get("q") or "")}
    if path == "browse":
        return 200, {"results": browse()}
    if path == "list":
        return 200, {"games": library()}
    if path == "search":
        return 200, {"q": qs.get("q", ""), "results": search(qs.get("q", ""))}
    if path == "cover":
        gid = re.sub(r"[^A-Z0-9]", "", (qs.get("id") or "").upper())[:6]
        return (302, {"location": cover_url(gid)}) if len(gid) == 6 else (404, {"error": "no id"})
    return 404, {"error": "unknown"}
