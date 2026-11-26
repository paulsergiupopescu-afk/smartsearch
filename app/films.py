"""Movies hub: discover films by country, movement, festival, award and genre, with posters.

No API keys needed:
  Wikidata SPARQL  curated collections (Bollywood, arthouse, Romanian New Wave…), ranked by how many
                   Wikipedias have an article about the film (a good "how notable is it" signal)
  Cinemeta         Stremio's IMDb-based catalog: popular now / top rated per genre, film details
  IMDb suggest     title search with posters
  Metahub          posters and backdrops by IMDb id (loaded by the browser directly)
Routes (under /api/x/films/, auth checked by server.py):
  GET cats                           collection groups
  GET list?c=&decade=&sort=&page=    one collection, 60 posters a page
  GET search?q=                      title search
  GET meta?id=tt…                    plot, cast, director, runtime, rating, trailer, "in library"
"""
import json, re, threading, time, urllib.error, urllib.parse, urllib.request

S = None   # server module
E = None   # engine module

POSTER = "https://images.metahub.space/poster/medium/{}/img"
BACKDROP = "https://images.metahub.space/background/medium/{}/img"
CINEMETA = "https://v3-cinemeta.strem.io"
PAGE = 60
FILM_TYPES = "wd:Q11424 wd:Q24869 wd:Q29168811 wd:Q202866 wd:Q93204"

FNW_DIRECTORS = "wd:Q53001 wd:Q53002 wd:Q55375 wd:Q50764 wd:Q167475 wd:Q229990 wd:Q218022 wd:Q312258 wd:Q55392 wd:Q170256"


def country(*qids, lang=None):
    """Made in one of these countries; with lang, also in that language (drops foreign co-productions)."""
    p = "?f wdt:P495 ?c . VALUES ?c { " + " ".join("wd:" + q for q in qids) + " }"
    if lang:
        p += " ?f wdt:P364 ?lang . VALUES ?lang { " + " ".join("wd:" + q for q in lang.split()) + " }"
    return p


# key, group, label, emoji, blurb, source
COLLECTIONS = [
    ("popular", "Discover", "Popular now", "🔥", "What people are watching right now.", {"cm": "top"}),
    ("classics", "Discover", "All-time greats", "⭐", "The most celebrated films ever made, ranked by how many Wikipedias cover them.", {"wd": ""}),

    ("bollywood", "World cinema", "Bollywood", "🇮🇳", "Hindi-language cinema from India, from Mother India to today.",
     {"wd": "?f wdt:P495 wd:Q668; wdt:P364 wd:Q1568 ."}),
    ("south-indian", "World cinema", "Tamil, Telugu & Malayalam", "🌴", "South Indian cinema: Kollywood, Tollywood, Mollywood and Sandalwood.",
     {"wd": "?f wdt:P364 ?l . VALUES ?l { wd:Q5885 wd:Q8097 wd:Q36236 wd:Q33673 }"}),
    ("romanian", "World cinema", "Romanian", "🇷🇴", "Romanian films, most notable first.", {"wd": country("Q218", lang="Q7913")}),
    ("korean", "World cinema", "Korean", "🇰🇷", "South Korean cinema.", {"wd": country("Q884", lang="Q9176")}),
    ("japanese", "World cinema", "Japanese", "🇯🇵", "Japanese cinema, from Ozu and Kurosawa to anime.", {"wd": country("Q17", lang="Q5287")}),
    ("french", "World cinema", "French", "🇫🇷", "French cinema.", {"wd": country("Q142", lang="Q150")}),
    ("italian", "World cinema", "Italian", "🇮🇹", "Italian cinema.", {"wd": country("Q38", lang="Q652")}),
    ("spanish", "World cinema", "Spanish", "🇪🇸", "Cinema from Spain.", {"wd": country("Q29", lang="Q1321")}),
    ("german", "World cinema", "German", "🇩🇪", "German cinema: Weimar, East, West and today.", {"wd": country("Q183", "Q713750", "Q16957", "Q41304", lang="Q188")}),
    ("scandinavian", "World cinema", "Nordic", "🇸🇪", "Sweden, Denmark, Norway, Finland and Iceland.", {"wd": country("Q34", "Q35", "Q20", "Q33", "Q189")}),
    ("russian", "World cinema", "Russian", "🇷🇺", "Russian-language cinema: Eisenstein and Tarkovsky to Balabanov and Zvyagintsev.",
     {"wd": country("Q159", "Q15180", "Q34266", "Q2184", lang="Q7737")}),
    ("soviet", "World cinema", "Soviet", "🎞️", "Films of the Soviet Union.", {"wd": country("Q15180")}),
    ("polish", "World cinema", "Polish", "🇵🇱", "Polish cinema.", {"wd": country("Q36", lang="Q809")}),
    ("iranian", "World cinema", "Iranian", "🇮🇷", "Iranian cinema: Kiarostami, Panahi, Farhadi…", {"wd": country("Q794", lang="Q9168")}),
    ("turkish", "World cinema", "Turkish", "🇹🇷", "Turkish cinema.", {"wd": country("Q43", lang="Q256")}),
    ("hongkong", "World cinema", "Hong Kong", "🇭🇰", "Hong Kong cinema: Wong Kar-wai, John Woo, Bruce Lee.", {"wd": country("Q8646")}),
    ("chinese", "World cinema", "Chinese", "🇨🇳", "Cinema of the People's Republic of China.", {"wd": country("Q148")}),
    ("latin", "World cinema", "Latin American", "🌎", "Mexico, Argentina, Brazil, Chile, Cuba and Colombia.", {"wd": country("Q96", "Q414", "Q155", "Q298", "Q241", "Q739")}),
    ("nigerian", "World cinema", "Nollywood", "🇳🇬", "Nigerian cinema.", {"wd": country("Q1033")}),

    ("arthouse", "Arthouse & festivals", "Arthouse", "🎭", "Art films, festival winners and the Criterion canon.",
     {"wd": "{ ?f wdt:P136 wd:Q1135802 } UNION { ?f wdt:P166 ?aw . VALUES ?aw { wd:Q179808 wd:Q209459 } } "
            "UNION { ?f wdt:P750 wd:Q1204187 } UNION { ?f wdt:P136 wd:Q790192 }"}),
    ("palme", "Arthouse & festivals", "Palme d'Or", "🌴", "Winners of the top prize at Cannes.", {"wd": "?f wdt:P166 wd:Q179808 ."}),
    ("golden-lion", "Arthouse & festivals", "Golden Lion", "🦁", "Winners of the top prize at Venice.", {"wd": "?f wdt:P166 wd:Q209459 ."}),
    ("golden-bear", "Arthouse & festivals", "Golden Bear", "🐻", "Winners of the top prize at Berlin.", {"wd": "?f wdt:P166 wd:Q154590 ."}),
    ("experimental", "Arthouse & festivals", "Experimental", "🌀", "Experimental and avant-garde film.", {"wd": "?f wdt:P136 wd:Q790192 ."}),

    ("romanian-new-wave", "Movements & eras", "Romanian New Wave", "🎬", "Romanian cinema since 2001: Mungiu, Puiu, Porumboiu, Jude, Netzer.",
     {"wd": country("Q218", lang="Q7913"), "y0": 2001}),
    ("french-new-wave", "Movements & eras", "French New Wave", "🚬", "Godard, Truffaut, Varda, Rohmer, Chabrol, Resnais… 1958–1973.",
     {"wd": country("Q142") + " ?f wdt:P57 ?dir . VALUES ?dir { " + FNW_DIRECTORS + " }", "y0": 1958, "y1": 1973}),
    ("neorealism", "Movements & eras", "Italian Neorealism", "🚲", "Italy 1943–1955: Rossellini, De Sica, Visconti.", {"wd": country("Q38", lang="Q652"), "y0": 1943, "y1": 1955}),
    ("japanese-golden", "Movements & eras", "Japanese Golden Age", "🗾", "Japan 1945–1970: Kurosawa, Ozu, Mizoguchi, Naruse.", {"wd": country("Q17", lang="Q5287"), "y0": 1945, "y1": 1970}),
    ("silent", "Movements & eras", "Silent era", "🎩", "Silent films.", {"wd": "?f wdt:P136 wd:Q226730 ."}),
    ("noir", "Movements & eras", "Film noir", "🕵️", "Shadows, rain and fatalism: classic noir, 1940–1959.", {"wd": "?f wdt:P136 wd:Q185867 .", "y0": 1940, "y1": 1959}),
    ("giallo", "Movements & eras", "Giallo", "🔪", "Italian thrillers: Argento, Bava, Fulci.", {"wd": "?f wdt:P136 wd:Q1332055 ."}),
    ("spaghetti", "Movements & eras", "Spaghetti western", "🤠", "Italian westerns: Leone, Corbucci.", {"wd": "?f wdt:P136 wd:Q212781 ."}),
    ("martial-arts", "Movements & eras", "Martial arts", "🥋", "Kung fu, wuxia and martial arts films.", {"wd": "?f wdt:P136 wd:Q1033891 ."}),
    ("ghibli", "Movements & eras", "Studio Ghibli", "🌳", "Miyazaki, Takahata and the Ghibli films.", {"wd": "?f wdt:P272 wd:Q182950 ."}),

    ("best-picture", "Awards", "Oscar: Best Picture", "🏆", "Every Academy Award winner for Best Picture.", {"wd": "?f wdt:P166 wd:Q102427 ."}),
    ("intl-feature", "Awards", "Oscar: International Feature", "🌍", "Winners of the Academy Award for Best International Feature.", {"wd": "?f wdt:P166 wd:Q105304 ."}),
]
GENRES = ["Drama", "Comedy", "Thriller", "Horror", "Sci-Fi", "Romance", "Crime", "Documentary", "Animation", "Action", "Adventure",
          "Fantasy", "Mystery", "War", "Western", "History", "Biography", "Family", "Sport"]
GENRE_EMOJI = {"Drama": "🎭", "Comedy": "😂", "Thriller": "😱", "Horror": "👻", "Sci-Fi": "🚀", "Romance": "💘", "Crime": "🔫",
               "Documentary": "🎥", "Animation": "✏️", "Action": "💥", "Adventure": "🧭", "Fantasy": "🐉", "Mystery": "🔍", "War": "🪖",
               "Western": "🌵", "History": "📜", "Biography": "👤", "Family": "👨‍👩‍👧", "Sport": "🏅"}
GENRE_QID = {"Drama": "Q130232", "Comedy": "Q157443", "Thriller": "Q2484376", "Horror": "Q200092", "Sci-Fi": "Q471839", "Romance": "Q1054574",
             "Crime": "Q959790", "Documentary": "Q93204", "Animation": "Q202866", "Action": "Q188473", "Adventure": "Q319221",
             "Fantasy": "Q157394", "Mystery": "Q1200678", "War": "Q369747", "Western": "Q172980", "History": "Q17013749",
             "Biography": "Q645928", "Family": "Q1361932"}
for g in GENRES:
    src = {"cm": "top", "genre": g}
    if g in GENRE_QID:
        src["wd"] = f"?f wdt:P136 wd:{GENRE_QID[g]} ."
    COLLECTIONS.append(("g-" + g.lower(), "Genres", g, GENRE_EMOJI.get(g, "🎬"),
                        f"{g} films: what's popular now, or the all-time most notable (pick a decade).", src))
COL = {c[0]: c for c in COLLECTIONS}

_mem, _mem_lock = {}, threading.Lock()
_want_lock = threading.Lock()


def mem_cached(key, ttl, fn):
    """In-memory cache with its own lifetime (catalogs that change daily)."""
    with _mem_lock:
        hit = _mem.get(key)
        if hit and hit[0] > time.time():
            return hit[1]
    val = fn()
    if val is not None:
        with _mem_lock:
            _mem[key] = (time.time() + ttl, val)
            if len(_mem) > 600:
                for k in sorted(_mem, key=lambda k: _mem[k][0])[:200]:
                    _mem.pop(k, None)
    return val


def get_json(url, timeout=30, accept="application/json"):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": accept})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


UA = "SmartSearch/1.0 (self-hosted home media server; movie browser)"
WD_LOCK = threading.Lock()      # Wikidata: one query at a time…
WD_GAP = 62                     # …and (while its outage rule is on) at most one a minute
_wd = {"next": 0.0, "want": [], "busy": None, "failed": {}}
WD_FIRST = ["russian", "classics", "bollywood", "arthouse", "romanian-new-wave", "palme", "french-new-wave", "korean", "ghibli", "noir",
            "best-picture", "japanese-golden", "romanian", "intl-feature", "neorealism", "giallo", "hongkong", "iranian"]


QLEVER = "https://qlever.dev/api/wikidata"
QL_GAP = 6.0


def qlever_sparql(pattern, y0=None, y1=None, limit=600):
    yf = ""
    if y0 or y1:
        yf = f"?f wdt:P577 ?dd . FILTER(YEAR(?dd) >= {y0 or 1880} && YEAR(?dd) <= {y1 or 2100})"
    return f"""PREFIX wd: <http://www.wikidata.org/entity/>
PREFIX wdt: <http://www.wikidata.org/prop/direct/>
PREFIX wikibase: <http://wikiba.se/ontology#>
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
SELECT ?f ?imdb ?links (SAMPLE(?le) AS ?en) (SAMPLE(?lm) AS ?mul) (MIN(?d) AS ?date) WHERE {{
  {pattern}
  ?f wdt:P31 ?ty . VALUES ?ty {{ {FILM_TYPES} }}
  {yf}
  ?f wdt:P345 ?imdb . FILTER(STRSTARTS(?imdb, "tt"))
  ?f wikibase:sitelinks ?links .
  OPTIONAL {{ ?f rdfs:label ?le FILTER(LANG(?le) = "en") }}
  OPTIONAL {{ ?f rdfs:label ?lm FILTER(LANG(?lm) = "mul") }}
  OPTIONAL {{ ?f wdt:P577 ?d }}
}} GROUP BY ?f ?imdb ?links ORDER BY DESC(?links) LIMIT {limit}"""


_ql = {"next": 0.0}
_backoff = {"until": 0.0, "n": 0}        # one back-off for both SPARQL services after a 429/503


def _retry_after(e, default):
    ra = (e.headers.get("Retry-After") or "").strip() if getattr(e, "headers", None) else ""
    if ra.isdigit():
        return int(ra)
    try:
        import email.utils
        return max(0, int(email.utils.parsedate_to_datetime(ra).timestamp() - time.time()))
    except Exception:
        return default


def _rate_limited(e):
    """Called on a 429/503: the whole loader pauses (exponential, max 1 h)."""
    _backoff["n"] += 1
    wait = max(_retry_after(e, 60), min(3600, 60 * 2 ** (_backoff["n"] - 1)))
    _backoff["until"] = time.time() + wait
    print(f"films: SPARQL rate limited, pausing {wait} s", flush=True)
QL_LOCK = threading.Lock()


def ql_get(q):
    with QL_LOCK:
        for attempt in range(4):
            time.sleep(max(0.0, _ql["next"] - time.time()))
            try:
                return get_json(QLEVER + "?" + urllib.parse.urlencode({"query": q}), timeout=90, accept="application/sparql-results+json")
            except urllib.error.HTTPError as e:
                if e.code != 429 or attempt == 1:
                    raise
                _ql["next"] = time.time() + min(_retry_after(e, 30), 120)
                continue
            finally:
                _ql["next"] = max(_ql["next"], time.time() + QL_GAP)


def wd_get(url):
    with WD_LOCK:
        for attempt in range(4):
            time.sleep(max(0.0, _wd["next"] - time.time()))
            try:
                return get_json(url, timeout=80, accept="application/sparql-results+json")
            except urllib.error.HTTPError as e:
                if e.code not in (429, 503) or attempt == 1:
                    raise
                _wd["next"] = time.time() + min(_retry_after(e, WD_GAP), 300)
            finally:
                _wd["next"] = max(_wd["next"], time.time() + WD_GAP)


def wd_peek(key):
    hit = S._cache.get("wdfilm3:" + key)
    return hit[1] if hit and hit[0] > time.time() else None


# ---------------------------------------------------------------- Wikidata collections
def sparql(pattern, y0=None, y1=None, limit=600):
    yf = ""
    if y0 or y1:
        yf = f"?f wdt:P577 ?dd . FILTER(YEAR(?dd) >= {y0 or 1880} && YEAR(?dd) <= {y1 or 2100})"
    return f"""SELECT ?f ?imdb ?fLabel ?links (MIN(?d) AS ?date) WHERE {{
  {{ SELECT DISTINCT ?f ?links WHERE {{
      {pattern}
      ?f wdt:P31 ?ty . VALUES ?ty {{ {FILM_TYPES} }}
      {yf}
      ?f wikibase:sitelinks ?links .
    }} ORDER BY DESC(?links) LIMIT {limit} }}
  ?f wdt:P345 ?imdb . FILTER(STRSTARTS(?imdb, "tt"))
  OPTIONAL {{ ?f wdt:P577 ?d }}
  SERVICE wikibase:label {{ bd:serviceParam wikibase:language "en,mul,ro,fr,it,es,de,pt,hi,ja,ko,zh,ru,sv,pl". ?f rdfs:label ?fLabel . }}
}} GROUP BY ?f ?imdb ?fLabel ?links ORDER BY DESC(?links)"""


def wd_fetch(key):
    src = COL[key][5]
    if True:
        try:
            d = ql_get(qlever_sparql(src["wd"], src.get("y0"), src.get("y1")))
        except Exception as e:
            print("films qlever", key, e, flush=True)
            if isinstance(e, urllib.error.HTTPError) and e.code in (429, 503):
                raise
            q = sparql(src["wd"], src.get("y0"), src.get("y1"))
            d = wd_get("https://query.wikidata.org/sparql?" + urllib.parse.urlencode({"query": q, "format": "json"}))
        out, seen = [], set()
        for b in d["results"]["bindings"]:
            tt = b["imdb"]["value"]
            if tt in seen:
                continue
            seen.add(tt)
            title = (b.get("en") or b.get("fLabel") or b.get("mul") or {}).get("value", "")
            if re.fullmatch(r"Q\d+", title):
                continue
            y = (b.get("date") or {}).get("value", "")[:4]
            if not title:
                continue
            out.append({"id": tt, "title": title, "year": int(y) if y.isdigit() else None, "n": int(float(b["links"]["value"]))})
        _backoff["n"] = 0
        return out or None


# ---------------------------------------------------------------- Cinemeta
def cm_item(m):
    y = str(m.get("releaseInfo") or m.get("year") or "")[:4]
    tt = m.get("imdb_id") or m.get("id") or ""
    return {"id": tt, "title": m.get("name") or "", "year": int(y) if y.isdigit() else None,
            "rating": m.get("imdbRating") or None}


def cm_page(catalog, genre=None, skip=0):
    extra = []
    if genre:
        extra.append("genre=" + urllib.parse.quote(genre))
    if skip:
        extra.append(f"skip={skip}")
    url = f"{CINEMETA}/catalog/movie/{catalog}" + ("/" + "&".join(extra) if extra else "") + ".json"

    def get():
        d = get_json(url, timeout=25)
        return [cm_item(m) for m in d.get("metas", []) if (m.get("imdb_id") or m.get("id") or "").startswith("tt")]
    return mem_cached(url, 6 * 3600, get) or []


# ---------------------------------------------------------------- views
def card(it):
    tt = it["id"]
    hit = E.in_library(it["title"], it.get("year"), "movies") if it.get("title") else None
    return {"id": tt, "title": it["title"], "year": it.get("year"), "rating": it.get("rating"),
            "poster": POSTER.format(tt), "alt": it.get("alt") or "", "lib": bool(hit)}


def cats(qs):
    groups = []
    for key, grp, label, emoji, blurb, src in COLLECTIONS:
        if not groups or groups[-1]["name"] != grp:
            groups.append({"name": grp, "items": []})
        groups[-1]["items"].append({"key": key, "label": label, "emoji": emoji, "blurb": blurb, "kind": "cm" if "cm" in src else "wd"})
    return {"groups": groups}


def listing(qs):
    key = qs.get("c") or "popular"
    if key not in COL:
        raise ValueError("unknown collection")
    _, grp, label, emoji, blurb, src = COL[key]
    page = max(1, min(int(qs.get("page") or 1), 50))
    limit = max(6, min(int(qs.get("limit") or PAGE), PAGE))
    head = {"key": key, "label": label, "emoji": emoji, "blurb": blurb, "group": grp}
    sorts = (["popular"] if "cm" in src else []) + (["notable", "newest", "oldest", "az"] if "wd" in src else [])
    head["sorts"] = sorts
    sort = qs.get("sort") if qs.get("sort") in sorts else sorts[0]
    if qs.get("decade", "").isdigit() and sort == "popular" and "wd" in src:
        sort = "notable"
    if sort == "popular":
        first = cm_page("top", src.get("genre"))
        per = len(first) or 50
        items = first if page == 1 else cm_page("top", src.get("genre"), (page - 1) * per)
        known = wd_peek(key) if "wd" in src else None
        return {**head, "kind": "cm", "sort": sort, "items": [card(x) for x in items[:limit]], "page": page,
                "pages": page + (1 if len(items) >= per else 0), "total": None,
                "decades": sorted({(x["year"] // 10) * 10 for x in known if x.get("year")}) if known else []}
    items = wd_peek(key)
    if items is None:          # never block a request thread: the page re-asks while the loader works
        empty = {**head, "kind": "wd", "items": [], "sort": sort, "decades": [], "page": 1, "pages": 1, "total": 0}
        if time.time() < _backoff["until"]:
            return {**empty, "pending": False, "error": "Wikidata is rate-limiting us — this list loads later.",
                    "retry_at": int(_backoff["until"])}
        if time.time() - _wd["failed"].get(key, 0) < 1800:
            return {**empty, "pending": False, "error": "This list couldn't be loaded from Wikidata — it retries in a while.",
                    "retry_at": int(_wd["failed"][key] + 1800)}
        with _want_lock:
            if key not in _wd["want"]:
                _wd["want"].insert(0, key)
            ahead = _wd["want"].index(key) + (1 if _wd["busy"] and _wd["busy"] != key else 0)
        return {**empty, "pending": True, "eta": int(ahead * 20 + 16)}
    decades = sorted({(x["year"] // 10) * 10 for x in items if x.get("year")})
    if qs.get("decade", "").isdigit():
        d = int(qs["decade"])
        items = [x for x in items if x.get("year") and d <= x["year"] < d + 10]
    if sort == "newest":
        items = sorted(items, key=lambda x: -(x.get("year") or 0))
    elif sort == "oldest":
        items = sorted(items, key=lambda x: x.get("year") or 9999)
    elif sort == "az":
        items = sorted(items, key=lambda x: re.sub(r"^(the|a|an|le|la|les|il|el|der|die|das)\s+", "", x["title"].lower()))
    total = len(items)
    chunk = items[(page - 1) * limit: page * limit]
    return {**head, "kind": "wd", "sort": sort, "items": [card(x) for x in chunk], "page": page,
            "pages": max(1, -(-total // limit)), "total": total, "decades": decades}


def search(qs):
    q = re.sub(r"\s+", " ", (qs.get("q") or "").strip())[:100]
    if len(q) < 2:
        return {"items": []}

    def imdb():
        slug = urllib.parse.quote(q.lower())
        d = get_json(f"https://v3.sg.media-imdb.com/suggestion/x/{slug}.json", timeout=15) or {}
        out = []
        for x in d.get("d", []):
            if not str(x.get("id", "")).startswith("tt") or x.get("qid") not in ("movie", "tvMovie", "video", "short"):
                continue
            img = (x.get("i") or {}).get("imageUrl", "")
            out.append({"id": x["id"], "title": x.get("l", ""), "year": x.get("y"), "stars": x.get("s", ""),
                        "alt": img.replace("._V1_.", "._V1_QL75_UX300_.") if img else ""})
        return out

    def cinemeta():
        d = get_json(f"{CINEMETA}/catalog/movie/top/search={urllib.parse.quote(q)}.json", timeout=20) or {}
        return [cm_item(m) for m in d.get("metas", []) if (m.get("imdb_id") or m.get("id") or "").startswith("tt")]
    res = []
    for fn in (imdb, cinemeta):
        try:
            res += mem_cached(f"fs:{fn.__name__}:{q.lower()}", 86400, fn) or []
        except Exception:
            continue
    seen, out = set(), []
    for x in res:
        if x["id"] not in seen:
            seen.add(x["id"])
            out.append(x)
    return {"items": [dict(card(x), stars=x.get("stars", "")) for x in out[:40]]}


def meta(qs):
    tt = qs.get("id", "")
    if not re.fullmatch(r"tt\d{5,10}", tt):
        raise ValueError("bad IMDb id")
    m = mem_cached("fm:" + tt, 86400, lambda: (get_json(f"{CINEMETA}/meta/movie/{tt}.json", timeout=20) or {}).get("meta")) or {}
    title = m.get("name") or qs.get("title") or ""
    y = str(m.get("releaseInfo") or m.get("year") or qs.get("year") or "")[:4]
    year = int(y) if y.isdigit() else None
    hit = E.in_library(title, year, "movies") if title else None
    trailer = next((t.get("source") for t in (m.get("trailers") or []) if t.get("source")), None)
    wt = E.film_titles(tt)                     # original title (+ Russian title of Russian/Soviet films), from Wikidata
    shown = {E._tkey(title)}
    orig = wt.get("original") if wt.get("original") and E._tkey(wt["original"]) not in shown else None
    shown.add(E._tkey(orig))
    ru = wt.get("ru") if wt.get("ru") and E._tkey(wt["ru"]) not in shown else None
    return {"id": tt, "title": title, "year": year, "original": orig, "orig_lang": wt.get("orig_lang") if orig else None, "ru_title": ru, "runtime": m.get("runtime") or "", "rating": m.get("imdbRating") or "",
            "genres": m.get("genres") or m.get("genre") or [], "director": m.get("director") or [], "cast": (m.get("cast") or [])[:8],
            "writer": (m.get("writer") or [])[:3], "country": m.get("country") or "", "awards": m.get("awards") or "",
            "description": m.get("description") or "", "poster": POSTER.format(tt), "backdrop": BACKDROP.format(tt),
            "trailer": trailer, "lib": hit and {"name": hit["name"], "path": hit["path"]},
            "genre_keys": {g: "g-" + g.lower() for g in (m.get("genres") or m.get("genre") or []) if g in GENRES}}


ROUTES = {"cats": cats, "list": listing, "search": search, "meta": meta}


def handle(sub, qs):
    fn = ROUTES.get(sub)
    if not fn:
        return 404, {"error": "not found"}
    return 200, fn(qs)


def warm():
    """Load the Wikidata collections in the background, one a minute: whatever someone opened first,
    then the home-page shelves, then the rest. Each one is cached for a week."""
    time.sleep(20)
    order = WD_FIRST + [c[0] for c in COLLECTIONS if "wd" in c[5] and c[0] not in WD_FIRST]
    while True:
        if time.time() < _backoff["until"]:
            time.sleep(min(60, _backoff["until"] - time.time() + 1))
            continue
        ok = lambda k: time.time() - _wd["failed"].get(k, 0) > 1800       # a failing query waits half an hour
        with _want_lock:
            key = next((k for k in _wd["want"] if wd_peek(k) is None and ok(k)), None)
        if not key:
            soon = [k for k in order if ok(k) and (S._cache.get("wdfilm3:" + k) or (0,))[0] < time.time() + 86400]
            key = soon[0] if soon else None
        if not key:
            time.sleep(60)
            continue
        _wd["busy"] = key
        try:
            val = wd_fetch(key)
            if not val:
                _wd["failed"][key] = time.time()
            else:
                with S._cache_lock:
                    S._cache["wdfilm3:" + key] = (time.time() + 7 * 86400, val)
                    S._cache_dirty[0] = True
        except urllib.error.HTTPError as e:
            print("films warm", key, e, flush=True)
            if e.code in (429, 503):
                _rate_limited(e)            # not the collection's fault: don't mark it failed
            else:
                _wd["failed"][key] = time.time()
        except Exception as e:
            print("films warm", key, e, flush=True)
            _wd["failed"][key] = time.time()
        finally:
            _wd["busy"] = None
            with _want_lock:
                if key in _wd["want"] and (wd_peek(key) is not None or key in _wd["failed"]):
                    _wd["want"].remove(key)
            time.sleep(10)


def bind(server_module, engine_module):
    global S, E
    S, E = server_module, engine_module
    threading.Thread(target=warm, daemon=True).start()
