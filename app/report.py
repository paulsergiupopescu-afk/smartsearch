"""report.py — Tape Lab correction reports for Media Hub (2026-11-30).

Reads the JSON reports a host-side Tape Lab writes to TAPELAB_REPORTS (default /tlreports, mount read-only) and
returns a compact version the app can draw: per side (speed, playback model, flags) and per track (speed in cents,
azimuth, gain, the EQ curve that was applied, the remaining tone difference to the reference, the YouTube
references used, and the verification checks).
  GET /api/x/report?n=<album folder>   one album (404 when the album never went through Tape Lab)
  GET /api/x/reports                   {names: {folder: {medium, tracks, verified, cents, t}}} for badges
"""
import json, math, os, time

DIR = os.environ.get("TAPELAB_REPORTS", "/tlreports")
CS = [31.5 * 2 ** (k / 3) for k in range(30) if 31.5 * 2 ** (k / 3) < 20500]     # 1/3-octave centres = tone[] bands
_cache = {}          # file -> (mtime, compact)
_index = {"t": 0, "names": {}}


def _num(x, nd=2):
    try:
        x = float(x)
        return None if math.isnan(x) or math.isinf(x) else round(x, nd)
    except (TypeError, ValueError):
        return None


def _curve(pairs, n=44):
    """[[f, dB], ...] (hundreds of points) -> n log-spaced points 20 Hz..20 kHz"""
    pts = [(float(f), float(v)) for f, v in (pairs or []) if f and f > 0 and v is not None]
    if len(pts) < 2:
        return []
    pts.sort()
    out, j = [], 0
    for i in range(n):
        f = 20 * (950 ** (i / (n - 1)))
        while j < len(pts) - 2 and pts[j + 1][0] < f:
            j += 1
        (f0, v0), (f1, v1) = pts[j], pts[j + 1]
        k = 0 if f1 == f0 else min(1, max(0, (math.log(max(f, f0)) - math.log(f0)) / (math.log(f1) - math.log(f0))))
        out.append([round(f), round(v0 + (v1 - v0) * k, 2)])
    return out


import re as _re
_V1 = [   # v1 flags -> what v1 actually DID; internal ones dropped
    (r"^degenerate", "several explanations fitted equally well, so only the correction they all agree on was applied"),
    (r"^(no usable tone|physical mode rejected)", "tone left as it is: no reliable tone match"),
    (r"^bad reference:?\s*(.+?) ref (\S+):", r"reference \2 left out (another master or a bad upload)"),
    (r"^speed outlier: own ([-+.\d]+) c", r"its reference is another master (\1 c), so the side's speed was used"),
    (r"^no_ref_side_model$", "no reference for this track: the side's values were used"),
    (r"^bad reference (\S+) dropped", r"reference \1 left out of the tone fit"),
]


def _plain(flags):
    out = []
    for f in flags or []:
        f = str(f)
        for pat, txt in _V1:
            if _re.search(pat, f):
                out.append(_re.sub(pat + ".*", txt, f) if "\\" in txt else txt); break
    return list(dict.fromkeys(out))[:6]


def _side(s):
    o = {"side": str(s.get("side", "")), "mode": s.get("eq_mode"), "speed_c": _num(s.get("speed_median_c"), 1),
         "flags": [], "decisions": [str(x) for x in (s.get("decisions") or [])][:8] or _plain(s.get("flags")),
         "alpha": s.get("alpha")}
    vm = s.get("vinyl_model")
    if vm:
        o["vinyl"] = {"applied": bool(vm.get("applied")), "res_khz": _num((vm.get("res_f0") or 0) / 1000, 1),
                      "res_db": _num(vm.get("res_gain_db"), 1)}
    if s.get("eq_mode") == "vinyl" and str(s.get("version") or "") >= "r2" and s.get("kind") == "vinyl":   # v2 vinyl
        pm = (s.get("diag") or {}).get("p_map") or {}
        o["vinyl"] = {"applied": (s.get("alpha") or 0) > 0, "res_khz": _num((pm.get("f0") or 0) / 1000, 1), "res_db": _num(pm.get("g"), 1),
                      "strength": s.get("alpha"), "curve10k": _num(s.get("curve_10k_db"), 1)}
        g, c = s.get("curve_grid_f"), s.get("final_curve")
        if g and c and len(g) == len(c): o["curve"] = _curve(list(zip(g, c)), 32)
        return o
    if s.get("eq_mode") == "physical" and str(s.get("version") or "") >= "r2":         # v2: MAP fit, cross-validated strength
        pm = (s.get("diag") or {}).get("p_map") or {}
        o["physical"] = {"format": s.get("format"), "model": "MAP", "tau_us": _num(pm.get("tau"), 1),
                         "spacing_um": _num(pm.get("d"), 2) if (pm.get("d") or 0) >= 0.3 else None, "fit_db": _num((s.get("diag") or {}).get("fit_rms_db"), 2),
                         "curve10k": _num(s.get("curve_10k_db"), 1)}
        g, c = s.get("curve_grid_f"), s.get("final_curve")
        if g and c and len(g) == len(c):
            o["curve"] = _curve(list(zip(g, c)), 32)
        return o
    if s.get("eq_mode") == "physical":
        b = s.get("best") or {}
        o["physical"] = {"format": s.get("format"), "model": s.get("model"), "tau_us": _num(b.get("tau"), 1),
                         "spacing_um": _num(s.get("spacing_um"), 2), "fit_db": _num(s.get("fit_rms_db"), 2),
                         "plausible": s.get("plausible"), "why": s.get("implausible_why"),
                         "degenerate": bool(s.get("degenerate")), "curve10k": _num(s.get("final_curve_10k"), 1)}
        g, c = s.get("curve_grid_f"), s.get("final_curve")
        if g and c and len(g) == len(c):
            o["curve"] = _curve(list(zip(g, c)), 32)
    return o


def _track(t, i):
    v = t.get("verify") or {}
    refs = [{"id": r.get("id"), "ch": r.get("channel"), "title": r.get("title"), "official": bool(r.get("official")),
             "used": bool(r.get("used")), "holdout": bool(r.get("holdout")), "cents": _num(r.get("cents"), 1), "conf": _num(r.get("conf"), 2)}
            for r in (t.get("refs") or [])][:8]
    tone = t.get("tone") or []
    return {"n": i + 1, "file": t.get("file"), "title": t.get("title") or os.path.splitext(str(t.get("file") or ""))[0],
            "side": str(t.get("side", "")), "dur": _num(t.get("duration"), 1), "cents": _num(t.get("cents"), 1),
            "override": bool(t.get("override")), "drift": _num(t.get("drift"), 2) if not isinstance(t.get("drift"), dict) else _num((t.get("drift") or {}).get("rms_c"), 2),
            "az_us": _num(t.get("az_us"), 1), "az_fix": _num(t.get("az_fix"), 1), "gain_db": _num(t.get("gain_db"), 1),
            "peak_db": _num(t.get("true_peak_db"), 2), "fixed": bool(t.get("fixed")), "flags": [],
            "decisions": [str(x) for x in (t.get("decisions") or []) if not _re.search(r": own (references|measurement)$", str(x))][:6] or _plain(t.get("flags")),
            "az_ref": _num(t.get("az_ref_us"), 1), "az_tape": _num(t.get("az_tape_us"), 1),
            "f_hi": _num(t.get("f_hi") or max([o.get("f_hi") or 0 for o in (t.get("obs") or [])] or [0]), 0),
            "eq": _curve(t.get("eq")), "tone": [_num(x, 2) for x in tone] if len(tone) == len(CS) else [],
            "refs": refs,
            "verify": {k: (_num(x, 2) if isinstance(x, float) else x) for k, x in v.items() if isinstance(x, (bool, int, float))}}


def _compact(path):
    with open(path) as f:
        d = json.load(f)
    modes = d.get("modes") or {}
    mk = next(iter(modes), None)
    m = modes.get(mk) or {}
    fmt = d.get("format") or {}
    tracks = [_track(t, i) for i, t in enumerate(m.get("tracks") or [])]
    cents = [t["cents"] for t in tracks if t["cents"] is not None]
    return {"name": os.path.splitext(os.path.basename(path))[0], "album": os.path.basename(str(d.get("album") or "")),
            "version": d.get("version"), "mode": mk, "medium": fmt.get("medium"), "format": fmt.get("label"),
            "standard": fmt.get("std"), "source": fmt.get("source"), "verified": bool(d.get("verified_all")), "held": bool(d.get("held")),
            "t": os.path.getmtime(path), "bands": [round(c) for c in CS],
            "speed_c": _num(sorted(cents)[len(cents) // 2], 1) if cents else None,
            "sides": [_side(s) for s in (m.get("sides") or [])], "tracks": tracks}


def _load(path):
    mt = os.path.getmtime(path)
    c = _cache.get(path)
    if c and c[0] == mt:
        return c[1]
    r = _compact(path)
    _cache[path] = (mt, r)
    if len(_cache) > 60:
        _cache.pop(next(iter(_cache)))
    return r


def index():
    """folder name -> small summary; rebuilt at most once a minute"""
    if time.time() - _index["t"] < 60:
        return _index["names"]
    names = {}
    try:
        files = [f for f in os.listdir(DIR) if f.endswith(".json")]
    except OSError:
        files = []
    for f in files:
        p = os.path.join(DIR, f)
        try:
            r = _load(p)
        except Exception:
            continue
        s = {"file": f, "medium": r["medium"], "tracks": len(r["tracks"]), "verified": r["verified"], "cents": r["speed_c"], "t": r["t"]}
        names[r["name"]] = s
        if r["album"] and r["album"] != r["name"]:
            names.setdefault(r["album"], s)
    _index.update(t=time.time(), names=names)
    return names


def handle(p, qs):
    if p == "reports":
        return 200, {"names": {k: {x: v[x] for x in ("medium", "tracks", "verified", "cents", "t")} for k, v in index().items()}}
    n = os.path.basename(str(qs.get("n", "")).strip())
    if not n:
        return 400, {"error": "which album?"}
    f = os.path.join(DIR, n + ".json")
    if not os.path.isfile(f):
        hit = index().get(n)
        f = os.path.join(DIR, hit["file"]) if hit else None
    if not f or not os.path.isfile(f):
        return 404, {"error": "No Tape Lab report for this album."}
    try:
        return 200, _load(f)
    except Exception as e:
        return 500, {"error": f"Report unreadable: {e}"}
