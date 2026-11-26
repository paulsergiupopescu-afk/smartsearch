"""DC++ (Direct Connect) source for Smart Search, through the AirDC++ Web Client API (optional).

Enabled when DCPP_USER and DCPP_PASS are set. AirDC++ is reached at DCPP_URL (default http://airdcpp:5600) and
searches whatever hubs you have joined in AirDC++.

Hard rules learned while wiring it up:
  * Hubs allow about ONE search per 48-60 s. A faster search is silently dropped ("Don't search too often") and the
    hub's timer restarts, so every Smart Search job shares one lock and searches at most once every SEARCH_GAP s.
  * Results arrive grouped per file (TTH) with one representative user; directory hits carry no size.
  * Without a port forward AirDC++ is in passive mode: a user flagged "passive" can't be reached by us, like a locked
    Soulseek share. Such folders are shown but marked, and a reachable alternative user is preferred.
"""
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request

URL = os.environ.get("DCPP_URL", "http://airdcpp:5600").rstrip("/") + "/api/v1"
USER = os.environ.get("DCPP_USER", "")
PASS = os.environ.get("DCPP_PASS", "")
ENABLED = bool(USER and PASS)
SEARCH_GAP = 60          # seconds between two hub searches (hubs: 1 search / 48-60 s); AirDC++ min_search_interval = 60 too
COLLECT = 25             # seconds to collect results after a search went out
TARGET = os.environ.get("DCPP_TARGET", "/Downloads/")   # download folder as AirDC++ sees it

E = None                 # engine module, set by bind()
_tok = {"v": None}
_tok_lock = threading.Lock()
_search_lock = threading.Lock()
_last = {"t": 0.0}
SKIP_EXT = {"jpg", "jpeg", "png", "gif", "bmp", "nfo", "txt", "log", "cue", "m3u", "m3u8", "sfv", "md5", "db", "ini",
            "url", "accurip", "ffp", "pdf", "dctmp"}


def bind(engine_module):
    global E
    E = engine_module
    if ENABLED:
        threading.Thread(target=_watch, daemon=True).start()


def _watch():
    """Folder downloads are repaired / moved to the next source even when nobody has the Downloads page open."""
    while True:
        time.sleep(20)
        try:
            with DD_LOCK:
                pending = bool(DD)
            if pending:
                _dir_downloads()
        except Exception:
            pass


# ---------------------------------------------------------------- API
def _login():
    r = urllib.request.Request(URL + "/sessions/authorize", json.dumps({"username": USER, "password": PASS}).encode(),
                               {"Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(r, timeout=15))["auth_token"]


def call(path, method="GET", body=None, timeout=30):
    for attempt in (0, 1):
        with _tok_lock:
            if not _tok["v"]:
                _tok["v"] = _login()
            tok = _tok["v"]
        r = urllib.request.Request(URL + path, json.dumps(body).encode() if body is not None else None,
                                   {"Content-Type": "application/json", "Authorization": tok}, method=method)
        try:
            raw = urllib.request.urlopen(r, timeout=timeout).read()
            return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            if e.code == 401 and attempt == 0:
                with _tok_lock:
                    _tok["v"] = None
                continue
            msg = e.read().decode("utf-8", "replace")[:200]
            try:
                msg = json.loads(msg).get("message", msg)
            except ValueError:
                pass
            raise RuntimeError(f"AirDC++ {e.code}: {msg}")


def status():
    try:
        hubs = call("/hubs", timeout=10)
        on = [h for h in hubs if h.get("connect_state", {}).get("id") == "connected"]
        return {"ok": True, "hubs": len(on), "total": len(hubs)}
    except Exception as e:
        return {"ok": False, "error": str(e)}


# ---------------------------------------------------------------- search
def _user(u):
    return {"cid": u.get("cid"), "hub_url": u.get("hub_url"), "nick": u.get("nicks") or "",
            "hub": (u.get("hub_names") or "")[:40], "passive": "passive" in (u.get("flags") or [])}


def _clean_pattern(q):
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s'&.-]+", " ", q)).strip()


def search(q, job=None, key="dc"):
    """One hub-wide search (rate-limited), returns AirDC++'s grouped results (list of dicts)."""
    pat = _clean_pattern(q)
    if not pat:
        return []
    prog = job["progress"].setdefault(key, {"results": 0, "done": False}) if job is not None else {}
    with _search_lock:
        wait = SEARCH_GAP - (time.time() - _last["t"])
        while wait > 0:
            if job is not None:
                if job.get("cancelled"):
                    return []
                job["dcstage"] = f"DC++: waiting {int(wait)} s for the hubs' search limit"
            time.sleep(min(wait, 2))
            wait = SEARCH_GAP - (time.time() - _last["t"])
        inst = call("/search", "POST", {"expiration": 30})
        sid = inst["id"]
        _last["t"] = time.time()
        try:
            r = call(f"/search/{sid}/hub_search", "POST", {"query": {"pattern": pat}})
            # AirDC++ spaces ALL searches (ours + its own source searches) min_search_interval = 60 s apart
            qt = (r.get("queue_time") or 0) / 1000
            t_send = time.time() + qt
            while time.time() < t_send:
                if job is not None:
                    if job.get("cancelled"):
                        return []
                    job["dcstage"] = f"DC++: in the hubs' queue, {int(t_send - time.time())} s"
                time.sleep(min(2, max(0.2, t_send - time.time())))
            _last["t"] = time.time()
            if job is not None:
                job["dcstage"] = "DC++: searching the hubs…"
            n, stable, t0 = -1, 0, time.time()
            while time.time() - t0 < COLLECT:
                time.sleep(2)
                c = call(f"/search/{sid}", timeout=10).get("result_count") or 0
                prog["results"] = c
                stable = stable + 1 if c == n and c > 0 else 0
                n = c
                if stable >= 4 or (job is not None and job.get("cancelled")):
                    break
            rs = call(f"/search/{sid}/results/0/500") if n else []
            # a passive representative user: look for reachable sources of the same file (one call per result)
            for r in rs:
                if r.get("users", {}).get("count", 1) > 1 and "passive" in (r["users"]["user"].get("flags") or []):
                    try:
                        kids = call(f"/search/{sid}/results/{r['id']}/children", timeout=10)
                        r["_alts"] = [k["user"] for k in kids if k.get("user")]
                    except Exception:
                        pass
            return rs
        finally:
            prog["done"] = True
            try:
                call(f"/search/{sid}", "DELETE", timeout=10)
            except Exception:
                pass


def groups(q, results, cat):
    """Grouped AirDC++ results -> one card per folder (like the Soulseek cards)."""
    allow = E.CATS.get(cat, {}).get("ext") if cat != "all" else None
    folders = {}
    for r in results:
        path = r.get("path") or ""
        typ = (r.get("type") or {}).get("id")
        u = r.get("users", {}).get("user") or {}
        users = [_user(u)] + [_user(a) for a in r.get("_alts", [])]
        if typ == "directory":
            d = path.rstrip("/")
            g = folders.setdefault(d, {"dir": d, "files": [], "users": {}, "dirhit": True, "slots": 0, "speed": 0, "hits": 0})
            g["dirhit"] = True
        else:
            name = r.get("name") or path.rsplit("/", 1)[-1]
            e = E.ext_of(name)
            if allow is not None and e not in allow:
                continue
            if allow is None and e in SKIP_EXT:
                continue
            d = path.rsplit("/", 1)[0]
            g = folders.setdefault(d, {"dir": d, "files": [], "users": {}, "dirhit": False, "slots": 0, "speed": 0, "hits": 0})
            g["files"].append({"name": name, "size": int(r.get("size") or 0), "tth": r.get("tth"), "ext": e})
        for x in users:
            if x["cid"]:
                g["users"].setdefault(x["cid"], x)
        g["slots"] = max(g["slots"], int((r.get("slots") or {}).get("free") or 0))
        g["speed"] = max(g["speed"], int(r.get("connection") or 0))
        g["hits"] = max(g["hits"], int(r.get("hits") or 1))
    out = []
    for g in folders.values():
        if not g["files"] and not g["dirhit"]:
            continue
        parts = [p for p in g["dir"].split("/") if p]
        folder = parts[-1] if parts else g["dir"]
        if re.fullmatch(r"(?i)(cd|disc|disk|side)\s*\d+|[\d\W]{1,4}", folder or "") and len(parts) > 1:
            folder = f"{parts[-2]} / {folder}"
        single = len(g["files"]) == 1 and not g["dirhit"]
        title = g["files"][0]["name"] if single else folder
        exts = {f["ext"] for f in g["files"]}
        gcat = cat if cat != "all" else (E.guess_cat_from_files(exts) if exts else "music")
        info = E.parse_release(title)
        tags = list(info["tags"])
        for e in sorted(exts, key=lambda x: -sum(1 for f in g["files"] if f["ext"] == x))[:3]:
            if e and not any(t["t"].lower() == e for t in tags):
                tags.append({"t": e.upper(), "c": "g" if e in E.S.LOSSLESS else ""})
        users = list(g["users"].values())
        reach = [u for u in users if not u["passive"]]
        best = (reach or users or [{}])[0]
        size = sum(f["size"] for f in g["files"])
        text = g["dir"] + " " + (title if single else "")
        out.append({
            "src": "dc", "title": title, "clean": info["clean"], "year": info.get("year"),
            "season": info.get("season"), "episode": info.get("episode"), "path": g["dir"],
            "user": best.get("nick", ""), "hub": best.get("hub", ""), "dir": g["dir"], "tags": tags, "size": size,
            "files": len(g["files"]), "partial": g["dirhit"] or None, "slot": g["slots"] > 0, "speed": g["speed"] // 8,
            "queue": 0, "locked": not reach, "unreachable": not reach, "sources": len(users), "cat": gcat,
            "route": E.detect_route(g["dir"], gcat, exts), "sport": None,
            "rel": E.relevance(q, text), "single": single,
            "ref": "d:" + json.dumps({"u": reach or users, "d": g["dir"], "f": g["files"] if single else None,
                                      "known": g["files"][:400]}),
        })
    return out


# ---------------------------------------------------------------- detail / grab
def parse_ref(ref):
    return json.loads(ref[2:])


def detail(val):
    files = val.get("known") or val.get("f") or []
    u = (val.get("u") or [{}])[0]
    out = {"kind": "dc", "user": u.get("nick"), "dir": val.get("d"),
           "files": [{"path": f["name"], "size": f["size"]} for f in files]}
    note = f"DC++ · {u.get('nick', '?')} on {u.get('hub', '?')}"
    if len(val.get("u") or []) > 1:
        note += f" · {len(val['u'])} sources"
    if u.get("passive"):
        note += " · this user is passive like us, so a direct download can't connect (forward AirDC++'s TCP port on your router)"
    elif not val.get("f"):
        note += " · Get downloads the whole folder (the list shows only the files the search matched)"
    out["note"] = note
    return out


DD = {}                  # directory download id -> {"rest": [users not tried yet], "path", "folder", "tried": [nicks]}
DD_LOCK = threading.Lock()
FAILED = {}              # folder downloads that could not be repaired (shown under "Needs attention")


def _order(users):
    """Reachable users first; among them the ones with a known hub name."""
    return sorted(users, key=lambda x: (bool(x.get("passive")), not x.get("hub")))


def _dir_download(u, path, folder):
    r = call("/filelists/directory_downloads", "POST", {"user": {"cid": u["cid"], "hub_url": u["hub_url"]},
                                                        "list_path": path.rstrip("/") + "/", "target_directory": TARGET,
                                                        "target_name": folder, "priority": -1})
    return r.get("id")


def grab(val, sel=None, cat="music", title=""):
    users = _order(val.get("u") or [])
    if not users:
        raise ValueError("no DC++ source for this result")
    u = users[0]
    who = {"cid": u["cid"], "hub_url": u["hub_url"]}
    d = val["d"]
    folder = [p for p in d.split("/") if p][-1] if d else "dcpp"
    files = sel or val.get("f")
    n = 0
    if files:
        known = {k["name"]: k for k in (val.get("known") or [])}
        picked = [known.get(f.get("name") or f.get("path"), f) for f in files]
        if val.get("f") and len(picked) == 1:     # a single file: its own bundle, straight into downloads/
            ff = picked[0]
            call("/queue/bundles/file", "POST", {"tth": ff["tth"], "size": ff.get("size") or 0, "time": 0,
                                                  "target_name": ff["name"], "target_directory": TARGET, "user": who, "priority": -1})
            n = 1
        else:                                     # a selection from a folder: one bundle named like the folder
            n = _tth_folder(u, folder, picked)
    else:
        did = _dir_download(u, d, folder)
        with DD_LOCK:
            DD[did] = {"rest": users[1:], "path": d, "folder": folder, "tried": [u.get("nick")], "t": time.time(),
                       "user": u, "known": val.get("known") or [], "fixed": False}
        n = len(val.get("known") or []) or 1
    return {"ok": True, "queued": n, "via": "DC++", "folder": folder, "user": u.get("nick"),
            "warn": "This user is passive like us — the download may not start until AirDC++'s TCP port is forwarded." if u.get("passive") else None}


def _seg_rx(seg):
    """Hubs with a legacy encoding turn characters they can't encode (♫, ă, ș…) into '?': match those as wildcards."""
    return re.compile("^" + ".{1,3}".join(re.escape(p) for p in seg.split("?")) + "$", re.I)


def resolve_path(u, path, timeout=90):
    """Find the real folder path in the user's file list (AirDC++ caches the list after the first fetch)."""
    cid = u["cid"]
    call("/filelists", "POST", {"user": {"cid": cid, "hub_url": u["hub_url"]}, "directory": "/"})
    t0 = time.time()
    while time.time() - t0 < timeout:
        st = (call(f"/filelists/{cid}", timeout=10).get("state") or {}).get("id")
        if st == "loaded":
            break
        time.sleep(2)
    cur = "/"
    for seg in [p for p in path.split("/") if p]:
        if cur != "/":
            call(f"/filelists/{cid}/directory", "POST", {"list_path": cur})
            for _ in range(15):
                if (call(f"/filelists/{cid}", timeout=10).get("location") or {}).get("path") == cur:
                    break
                time.sleep(1)
        items = call(f"/filelists/{cid}/items/0/5000", timeout=20)
        items = items.get("items", []) if isinstance(items, dict) else items
        dirs = [x for x in items if (x.get("type") or {}).get("id") == "directory"]
        hit = next((x for x in dirs if x["name"] == seg), None) or next((x for x in dirs if _seg_rx(seg).match(x["name"])), None)
        if not hit:
            return None
        cur = hit["path"]
    return cur


def _tth_folder(u, folder, known):
    """Known files (name, size, TTH) -> ONE directory bundle; AirDC++ adds other users with the same files as sources."""
    fs = [{"name": f["name"], "tth": f["tth"], "size": f.get("size") or 0, "time": 0} for f in known if f.get("tth")]
    if not fs:
        return 0
    call("/queue/bundles/directory", "POST", {"target_name": folder, "target_directory": TARGET,
                                              "user": {"cid": u["cid"], "hub_url": u["hub_url"]}, "priority": -1, "files": fs})
    return len(fs)


def _repair(did, meta, err):
    """A folder download failed: fix a mangled path, else download the files we know by TTH, else next source."""
    try:
        call(f"/filelists/directory_downloads/{did}", "DELETE", timeout=10)
    except Exception:
        pass
    with DD_LOCK:
        DD.pop(did, None)
    if "not found" in (err or "").lower() and not meta.get("fixed"):
        try:
            real = resolve_path(meta["user"], meta["path"])
        except Exception:
            real = None
        if real:
            nid = _dir_download(meta["user"], real, meta["folder"])
            with DD_LOCK:
                DD[nid] = dict(meta, path=real, fixed=True)
            return f"found the real folder name, downloading from {meta['user'].get('nick')}"
        if meta.get("known"):
            n = _tth_folder(meta["user"], meta["folder"], meta["known"])
            if n:
                return f"downloading the {n} file(s) the search found, by TTH"
    if meta.get("rest"):
        nxt = meta["rest"].pop(0)
        nid = _dir_download(nxt, meta["path"], meta["folder"])
        with DD_LOCK:
            DD[nid] = dict(meta, user=nxt, tried=meta["tried"] + [nxt.get("nick")], fixed=False)
        return f"trying {nxt.get('nick')} ({err or 'previous source failed'})"
    return None


def _dir_downloads():
    """Folder downloads still waiting for the user's file list; a failed one moves on to the next source."""
    out = []
    try:
        dds = call("/filelists/directory_downloads", timeout=15)
    except Exception:
        return out
    lists = {}
    if any(x.get("state") not in ("failed", "downloaded") for x in dds):
        try:
            for tr in call("/transfers", timeout=10):
                if (tr.get("type") or {}).get("content_type") == "filelist" and tr.get("download"):
                    lists[(tr.get("user") or {}).get("cid")] = tr
        except Exception:
            pass
    for x in dds:
        did, stt = x.get("id"), x.get("state")
        with DD_LOCK:
            meta = DD.get(did)
        if stt == "failed" and meta and not meta.get("busy"):
            meta["busy"] = True          # repairing can take a minute (file list); run it off the request path
            def work(did=did, meta=meta, err=x.get("error")):
                note = None
                try:
                    note = _repair(did, meta, err)
                except Exception as e:
                    note = None
                    meta["error"] = f"{err}; repair failed: {e}"
                if not note:
                    with DD_LOCK:
                        FAILED[did] = {"folder": meta["folder"], "error": meta.get("error") or err,
                                       "tried": meta["tried"], "t": meta["t"]}
            threading.Thread(target=work, daemon=True).start()
        if stt == "failed" and meta:
            out.append({"id": f"dd{did}", "folder": meta["folder"], "title": meta["folder"], "size": 0, "progress": 0,
                        "speed": 0, "state": "Queued", "detail": f"{x.get('error') or 'failed'} — repairing…", "sources": "",
                        "added": int(meta["t"]), "files": 1, "dd": True})
            continue
        if stt == "failed":
            tried = ", ".join((meta or {}).get("tried") or [x.get("user", {}).get("nicks") or "?"])
            out.append({"id": f"dd{did}", "folder": x.get("target_name"), "title": x.get("target_name"), "size": 0,
                        "progress": 0, "speed": 0, "state": "Failed", "detail": f"{x.get('error') or 'failed'} (tried {tried})",
                        "sources": "", "added": int((meta or {}).get("t") or 0), "files": 1, "dd": True})
        elif stt != "downloaded":
            out.append({"id": f"dd{did}", "folder": x.get("target_name"), "title": x.get("target_name"), "size": 0,
                        "progress": 0, "speed": 0, "state": "Queued",
                        "detail": (lambda tr, nick: f"getting {nick}'s file list · {round(100 * tr['bytes_transferred'] / tr['size'])}% of {round(tr['size'] / 2**20)} MB"
                                   if tr and tr.get("size") else f"getting the file list from {nick}")(
                                       lists.get((x.get("user") or {}).get("cid")), (x.get("user") or {}).get("nicks", "?")), "sources": "",
                        "added": int((meta or {}).get("t") or time.time()), "files": 1, "dd": True})
    return out


# ---------------------------------------------------------------- downloads
def bundles():
    out = []
    try:
        bs = call("/queue/bundles/0/200", timeout=15)
    except Exception as e:
        return out, f"AirDC++: {e}"
    for b in bs:
        st = b.get("status") or {}
        size = b.get("size") or 0
        done = b.get("downloaded_bytes") or 0
        sid = st.get("id", "")
        state = ("Done" if st.get("finished") or sid in ("completed", "shared", "downloaded")
                 else "Failed" if sid in ("failed_missing", "validation_error", "download_error") or st.get("failed")
                 else "Downloading" if (b.get("speed") or 0) > 0 or sid == "downloading" else "Queued")
        out.append({"id": b.get("id"), "folder": b.get("name"), "title": b.get("name"), "size": size,
                    "progress": (done / size) if size else (1.0 if state == "Done" else 0), "speed": b.get("speed") or 0,
                    "state": state, "detail": st.get("str", ""), "sources": (b.get("sources") or {}).get("str", ""),
                    "added": int(b.get("time_added") or 0), "files": (b.get("type") or {}).get("files") or 1})
    out += _dir_downloads()
    with DD_LOCK:
        for did, f in list(FAILED.items()):
            out.append({"id": f"dd{did}", "folder": f["folder"], "title": f["folder"], "size": 0, "progress": 0, "speed": 0,
                        "state": "Failed", "detail": f"{f['error'] or 'failed'} (tried {', '.join(x or '?' for x in f['tried'])})",
                        "sources": "", "added": int(f["t"]), "files": 1, "dd": True})
    out.sort(key=lambda x: x["added"], reverse=True)
    return out, None


def action(b):
    act, bid = b.get("action"), str(b.get("id"))
    if bid.startswith("dd"):          # a folder download still waiting for its file list
        if act == "dc_remove":
            k = int(bid[2:]) if bid[2:].isdigit() else bid[2:]
            with DD_LOCK:
                DD.pop(k, None)
                gone = FAILED.pop(k, None)
            if not gone:
                call(f"/filelists/directory_downloads/{bid[2:]}", "DELETE")
            return {"ok": True}
        raise ValueError("still fetching the file list — try again in a moment")
    if act == "dc_remove":
        call(f"/queue/bundles/{bid}/remove", "POST", {"remove_finished": False})
    elif act == "dc_search":
        call(f"/queue/bundles/{bid}/search", "POST", {})
    elif act == "dc_clear":
        call("/queue/bundles/remove_completed", "POST", {})
    else:
        raise ValueError("unknown DC++ action")
    return {"ok": True}
