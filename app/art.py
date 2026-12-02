"""Artwork for the Progress page (2026-11-28).

GET /api/x/art?kind=music|movie|tv&n=<name>&fmt=<vinyl|cassette|reel|cd|...>  ->  302 to an image (404 when none).
- music: the cover of a release IN THAT FORMAT (MusicBrainz release search with format:, cover from the Cover Art
  Archive), so a cassette shows the cassette's cover and a reel its box. Falls back to the album's release-group cover,
  then to Deezer (music.cover).
- movie / tv: the poster from IMDb's public suggestion endpoint (no key).
Results (and misses) are cached for 7 days through S.cached.
"""
import os, re, urllib.parse

S = E = M = None
MB = "https://musicbrainz.org/ws/2"
FMT = {"vinyl": "Vinyl", "lp": "Vinyl", "cassette": "Cassette", "mc": "Cassette", "tape": "Cassette",
       "reel": "Reel-to-reel", "reel-to-reel": "Reel-to-reel", "cd": "CD", "sacd": "SACD", "dvd-audio": "DVD-Audio"}


def bind(server_module, engine_module, music_module):
    global S, E, M
    S, E, M = server_module, engine_module, music_module


TECH = re.compile(r"(?:^|[\s\-_.])(?:FLAC|MP3|ALAC|WAV|AIFF|DSD\d*|SACD|AAC|OGG|OPUS|\d{2,3}\s?kbps|\d{2}\s?-?bit|\d{2,3}(?:[.,]\d)?\s?khz"
                  r"|\d{2}[-_/]\d{2,3}(?:\.\d)?|web(?:-?dl)?|vinyl\s?rip|cd\s?rip|tape\s?rip|lossless|hi-?res|remaster(?:ed)?|deluxe|r2r|\d{1,2}(?:\.\d)?\s?ips)\b", re.I)


def clean_music(name):
    """'Artist - 1987 - Album (Deluxe) [FLAC tracks] (1987)-FLAC 24BIT' -> ('Artist', 'Album', '1987')."""
    n = name or ""
    while re.match(r"\s*[\[(][^\])]*[\])]\s*-?\s", n):         # leading genre / source tags, even "[SOUL-FUNK)"
        n = re.sub(r"^\s*[\[(][^\])]*[\])]\s*-?\s*", "", n, count=1)
    n = re.sub(r"\[[^\]]*\]|\{[^}]*\}", " ", n)
    year = (re.search(r"\((19|20)\d\d\)", n) or re.search(r"\b(19|20)\d\d\b", n) or [None])[0]
    year = re.sub(r"\D", "", year) if year else ""
    n = re.sub(r"\([^)]*\)", " ", n).replace("_", " ")
    m = TECH.search(n)
    if m and re.search(r"[A-Za-z]{2}", n[:m.start()]):
        n = n[:m.start()]
    parts = [p.strip(" -.,") for p in re.split(r"\s+[-–]\s+", n) if p.strip(" -.,")]
    parts = [p for p in parts if not re.fullmatch(r"(19|20)\d\d", p)]
    artist, album = (parts[0], " - ".join(parts[1:])) if len(parts) > 1 else ("", parts[0] if parts else "")
    album = re.sub(r"^(19|20)\d\d\s+", "", album)
    album = re.sub(r"\s+", " ", album).strip(" -_.\"'")
    return artist.strip(" \"'"), album, year


def _caa_front(rid, group=False):
    d = S.cached(f"caa{'g' if group else ''}{rid}", lambda: _caa_json(rid, group))
    for im in (d or {}).get("images", []):
        if im.get("front"):
            th = im.get("thumbnails") or {}
            u = th.get("500") or th.get("large") or th.get("250") or im.get("image") or ""
            return u.replace("http://", "https://", 1)      # the app is served over https
    return ""


def _caa_json(rid, group):
    try:
        return S.http_json(f"https://coverartarchive.org/{'release-group' if group else 'release'}/{rid}", timeout=12)
    except Exception:
        return {}           # 404 = no artwork; cached as "nothing" so it isn't asked again for a week


def music_art(name, fmt):
    artist, album, year = clean_music(name)
    if not album:
        return ""
    f = FMT.get((fmt or "").lower().strip(), "")

    def find():
        # MusicBrainz formats are '12" Vinyl', 'Cassette', 'Reel-to-reel'...: search every edition, pick the format here
        q = f'release:"{album}"' + (f' AND artist:"{artist}"' if artist else "")
        d = S.mb.get(f"{MB}/release?query={urllib.parse.quote(q)}&limit=60&fmt=json")
        if d is None:
            return None             # MusicBrainz unreachable: don't remember a miss
        rels = [r for r in d.get("releases", []) if r.get("score", 0) >= 80]
        # the requested format first, then the right year, then the most "official" looking ones
        def rank(r):
            media = " ".join(m.get("format") or "" for m in r.get("media", []))
            return (f.lower() in media.lower() if f else True, bool(year) and (r.get("date") or "").startswith(year),
                    r.get("status") == "Official", r.get("score", 0))
        rels.sort(key=rank, reverse=True)
        fmt_rels = [r for r in rels if not f or f.lower() in " ".join(m.get("format") or "" for m in r.get("media", [])).lower()]
        for r in fmt_rels[:6]:
            u = _caa_front(r["id"])
            if u:
                return u
        for r in rels[:3]:          # no artwork for any release in that format: the album's general cover
            g = (r.get("release-group") or {}).get("id")
            if g:
                u = _caa_front(g, group=True)
                if u:
                    return u
        return ""

    url = S.cached(f"art|{S.norm(artist)}|{S.norm(album)}|{year}|{f}", find)
    if not url and M:
        url = M.cover({"a": artist, "t": album})
    return url or ""


def clean_video(name):
    """'The.Movie.2023.1080p.WEB-DL.x264-GRP' -> ('The Movie', '2023', 'S01E02' or '')."""
    n = re.sub(r"\[[^\]]*\]|\{[^}]*\}", " ", name or "")
    n = re.sub(r"\.(mkv|mp4|avi|ts|m4v)$", "", n, flags=re.I)
    if n.count(".") >= 2 and " " not in n.strip():
        n = n.replace(".", " ")
    n = n.replace("_", " ")
    n = re.sub(r"\((?!\s*(?:19|20)\d\d\s*\))[^)]*\)", " ", n)       # (anything but a bare year)
    ep = re.search(r"\bS(\d{1,2})E(\d{1,3})\b", n, re.I)
    m = re.search(r"\(?\b((?:19|20)\d\d)\b\)?", n)
    cut = min([x.start() for x in (ep, m) if x] or [len(n)])
    title = re.split(r"\b(2160p|1080p|720p|480p|4k|uhd|web[- ]?dl|webrip|bluray|blu-ray|bdrip|remux|hdtv|dvdrip|x26[45]|h ?26[45]|hevc)\b",
                     n[:cut], flags=re.I)[0]
    title = re.sub(r"\s+", " ", title).strip(" -.(\"'")
    return title, (m.group(1) if m else ""), (f"S{int(ep.group(1)):02d}E{int(ep.group(2)):02d}" if ep else "")


def poster(name, kind):
    title, year, _ = clean_video(name)
    if not title:
        return ""

    def find():
        try:
            d = S.http_json("https://v3.sg.media-imdb.com/suggestion/x/" + urllib.parse.quote(title.lower()[:60]) + ".json", timeout=12) or {}
        except Exception:
            return None
        best, best_sc = "", 0.0
        for x in d.get("d", []):
            img = (x.get("i") or {}).get("imageUrl")
            if not img or not str(x.get("id", "")).startswith("tt"):
                continue
            sc = S.ratio(S.norm(x.get("l")), S.norm(title))
            if year and x.get("y"):
                sc += 0.3 if abs(int(x["y"]) - int(year)) <= 1 else -0.3
            q = (x.get("qid") or "").lower()
            if kind == "tv":
                sc += 0.15 if q.startswith("tv") else -0.1
            elif kind == "movie":
                sc += 0.15 if q in ("movie", "tvmovie") else 0
            if sc > best_sc:
                best, best_sc = img, sc
        return re.sub(r"\._V1_.*\.jpg$", "._V1_UX300_.jpg", best) if best_sc >= 0.75 else ""

    return S.cached(f"poster|{kind}|{S.norm(title)}|{year}", find) or ""


def handle(qs):
    kind, name = (qs.get("kind") or "music").lower(), (qs.get("n") or "")[:300]
    if kind == "music" and name:                     # 2026-12-01: albums already in the library use THEIR cover.jpg (exact edition,
        import os                                    # works for Cyrillic names); online lookup only for things not filed yet
        n = os.path.basename(name)
        if any(os.path.isfile(os.path.join(os.environ.get("LIBRARY_DIR", "/media"), "music", n, c)) for c in ("cover.jpg", "cover.png", "folder.jpg", "front.jpg")):
            return 302, {"location": "/deck/cover?" + urllib.parse.urlencode({"n": n})}
    try:
        u = poster(name, kind) if kind in ("movie", "movies", "tv", "anime") else music_art(name, qs.get("fmt", ""))
    except Exception as e:
        print("art failed", kind, name, e, flush=True)
        u = ""
    return (302, {"location": u}) if u else (404, {"error": "no artwork"})


# ---------------------------------------------------------------- Tape Lab queue edits from the Progress page (2026-11-28)
# Writes /data/tapelab-order.json; a host-side Tape Lab runner (HOST_TOOLS=1) applies it to the
# queue (order, queued<->paused, removed).
def tl_order(body):
    cfg = E._load("tapelab-order.json", {}) or {}
    cfg.setdefault("order", []); cfg.setdefault("paused", []); cfg.setdefault("removed", {})
    op, name = body.get("op"), str(body.get("name") or "")[:300]
    if op == "order":
        cfg["order"] = [str(n)[:300] for n in (body.get("order") or [])][:500]
    elif op == "pause" and name and name not in cfg["paused"]:
        cfg["paused"].append(name)
    elif op == "resume" and name:
        cfg["paused"] = [n for n in cfg["paused"] if n != name]
    elif op == "delete" and name:
        cfg["removed"][name] = int(__import__("time").time())
        cfg["paused"] = [n for n in cfg["paused"] if n != name]
        cfg["order"] = [n for n in cfg["order"] if n != name]
    elif op == "dismiss" and name:                 # 2026-11-30 Media Hub "Remove from list": a failed / stopped album leaves Needs you
        cfg.setdefault("dismiss", {})[name] = int(__import__("time").time())
    elif op == "retry" and name:                   # 2026-11-28: "Try again" on failed / waiting / finished albums
        cfg.setdefault("retry", {})[name] = int(__import__("time").time())
    elif op == "prio" and name:                    # 2026-12-01 max = before everything + Tape Lab on, high = after the max ones, normal = queue order
        lv = body.get("prio") if body.get("prio") in ("max", "high", "normal") else "normal"
        P = cfg.setdefault("prio", {})
        if lv == "normal": P.pop(name, None)
        else: P[name] = lv
        cfg["paused"] = [n for n in cfg["paused"] if n != name]
        rest = [n for n in cfg["order"] if n != name]
        if lv != "normal": rest.insert(0, name)
        rank = {"max": 0, "high": 1}
        cfg["order"] = sorted(rest, key=lambda n: rank.get(P.get(n), 2))
        if lv == "max": cfg["paused_all"] = False
    elif op != "get":
        raise ValueError("unknown queue action")
    if op != "get":
        cfg["t"] = int(__import__("time").time())
        E._save("tapelab-order.json", cfg)
    return cfg
