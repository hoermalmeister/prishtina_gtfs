"""
Změří skutečné jízdní doby úseků z opakovaných odpovědí /buses/{id}/upcomingStations.
Průjezd zastávkou = okamžik, kdy se objeví v passed_stations (střed mezi dvěma vzorky).
Doba mezi dvěma průjezdy se rozdělí na úseky poměrem podle odhadu navigace (ETA),
případně podle vzdálenosti.

Navíc z poloh (positions.jsonl ze sběrače): průjezd zastávkou = okamžik, kdy trajektorie
vozidla projede do POS_RADIUS_M od zastávky. Počítá se pro všechny směry nezávisle na
lince, kterou vozidlo hlásí – stačí, aby projelo zastávky směru ve správném pořadí.

Použití: python measure_runtimes.py upcoming_samples.jsonl [positions.jsonl …] raw.json.gz travel_times.json
Výstup: travel_times.json
  {směr: {"a>b": {"obs_min": průměr, "n": počet, "eta_min": průměr ETA, "km": vzdálenost}}}
"""
import gzip, json, math, statistics, sys
from collections import defaultdict

samples_files, raw_path, out_path = sys.argv[1:-2], sys.argv[-2], sys.argv[-1]
raw = json.load(gzip.open(raw_path, "rt", encoding="utf-8")) if raw_path.endswith(".gz") else json.load(open(raw_path, encoding="utf-8"))
stations = {s["_id"]: s["geometry"]["coordinates"] for s in raw["stations"]["data"]}
order = {}
for L in raw["zones"]["data"]:
    for k in ("on_line_going", "on_line_return"):
        d = L.get(k)
        if d:
            order[d["_id"]] = [s["_id"] for s in d["ordered_stations"]]

def km(a, b):
    (lo1, la1), (lo2, la2) = stations[a], stations[b]
    return 6371 * math.hypot(math.radians(lo2 - lo1) * math.cos(math.radians(la1)), math.radians(la2 - la1))

rows = []
positions = []          # (t, [[id, číslo, směr, lon, lat], …])
seen = set()
for f in samples_files:
    for line in open(f, encoding="utf-8"):
        if not line.strip():
            continue
        r = json.loads(line)
        if "v" in r and "response" not in r:
            positions.append((r["t"], r["v"]))
            continue
        key = (round(r["t"], 3), r["vehicle"]["_id"])
        if key in seen or not isinstance(r.get("response"), dict) or not r["response"].get("success"):
            continue
        seen.add(key)
        rows.append(r)
        c = r["vehicle"].get("coordinates")
        if c:   # i polohy ze vzorků upcomingStations (asi 1× za minutu) se vyhodnotí jako trajektorie
            positions.append((r["t"], [[r["vehicle"]["_id"], r["vehicle"].get("number"), r["vehicle"].get("line_id"), c[0], c[1]]]))

# ETA přírůstky po úsecích
eta = defaultdict(list)
for r in rows:
    up = r["response"]["data"].get("upcoming_stations") or []
    for a, b in zip(up, up[1:]):
        if isinstance(a["distance_to_station_min"], int) and isinstance(b["distance_to_station_min"], int):
            eta[(a["line_id"], a["_id"], b["_id"])].append(b["distance_to_station_min"] - a["distance_to_station_min"])

def weight(d, a, b):
    e = eta.get((d, a, b))
    if e and len(e) >= 3:
        return max(statistics.mean(e), 0.2)
    return max(km(a, b) * 3.5, 0.2)          # 3.5 min/km jako záloha

# průjezdy po vozidlech
byv = defaultdict(list)
for r in rows:
    byv[r["vehicle"]["_id"]].append(r)
obs = defaultdict(list)
spans_used = spans_dropped = 0
for vid, vs in byv.items():
    vs.sort(key=lambda r: r["t"])
    prev = None
    events = []   # (t, index) v rámci jedné jízdy
    def flush():
        global spans_used, spans_dropped
        for (t1, i1, d), (t2, i2, _d) in zip(events, events[1:]):
            if i2 <= i1:
                continue
            ids = order[d]
            segs = list(zip(ids[i1:i2], ids[i1 + 1:i2 + 1]))
            dur = (t2 - t1) / 60
            dist = sum(km(a, b) for a, b in segs)
            # vyřaď stání (pod 3 km/h) a nesmyslně rychlé úseky (nad 70 km/h)
            if dur <= 0 or dist / (dur / 60) < 3 or dist / (dur / 60) > 70 or dur > 45:
                spans_dropped += 1
                continue
            spans_used += 1
            w = [weight(d, a, b) for a, b in segs]
            tot = sum(w)
            for (a, b), wi in zip(segs, w):
                obs[(d, a, b)].append(dur * wi / tot)
    for r in vs:
        d = r["vehicle"]["line_id"]
        if d not in order:
            continue
        passed = [s["_id"] for s in r["response"]["data"].get("passed_stations") or []]
        if prev is not None:
            pd, pp, pt = prev
            if pd != d or not set(pp) <= set(passed):          # nová jízda
                flush(); events = []
            else:
                new = [s for s in passed if s not in pp]
                if new:
                    ids = order[d]
                    idx = max((i for i, s in enumerate(ids) if s in new), default=None)
                    if idx is not None:
                        events.append(((pt + r["t"]) / 2, idx, d))
        prev = (d, passed, r["t"])
    flush()

# --- průjezdy z poloh ---------------------------------------------------------------------
POS_RADIUS_M = 60        # trajektorie musí projet tak blízko zastávky
POS_MAX_GAP_S = 120      # delší výpadek poloh = nová trajektorie
POS_MAX_SKIP = 3         # průjezd smí vynechat nejvýš tolik zastávek směru (rozdělí se poměrem)
GRID = 0.002             # buňka mřížky (~170 × 220 m)


def xy(lon, lat):
    return lon * 111320 * math.cos(math.radians(42.66)), lat * 110574


def visits_of(traj, grid):
    """Návštěvy zastávek na trajektorii: {stop: [(t_vjezd, t_výjezd), …]}."""
    hits = defaultdict(list)                       # stop -> [(index úseku, t)]
    for i, ((t1, lo1, la1), (t2, lo2, la2)) in enumerate(zip(traj, traj[1:])):
        A, B = xy(lo1, la1), xy(lo2, la2)
        dx, dy = B[0] - A[0], B[1] - A[1]
        L2 = dx * dx + dy * dy
        cells = {(int(lo // GRID) + a, int(la // GRID) + b) for lo, la in ((lo1, la1), (lo2, la2))
                 for a in (-1, 0, 1) for b in (-1, 0, 1)}
        for c in cells:
            for sid in grid.get(c, ()):
                P = xy(*stations[sid])
                f = 0.0 if L2 == 0 else max(0.0, min(1.0, ((P[0] - A[0]) * dx + (P[1] - A[1]) * dy) / L2))
                if math.hypot(P[0] - A[0] - f * dx, P[1] - A[1] - f * dy) <= POS_RADIUS_M:
                    hits[sid].append((i, t1 + f * (t2 - t1)))
    out = {}
    for sid, h in hits.items():
        h.sort()
        vis, cur = [], [h[0]]
        for a, b in zip(h, h[1:]):
            if b[0] - a[0] <= 1:
                cur.append(b)
            else:
                vis.append(cur); cur = [b]
        vis.append(cur)
        out[sid] = [(v[0][1], v[-1][1]) for v in vis]
    return out


pos_used = pos_dropped = 0
if positions:
    positions.sort(key=lambda x: x[0])
    trajs = defaultdict(list)
    for t, vs in positions:
        for vid, _num, _d, lon, lat in vs:
            trajs[vid].append((t, lon, lat))
    stop_dirs = defaultdict(list)                   # stop -> [(směr, index)]
    for d, ids in order.items():
        for i, sid in enumerate(ids):
            if sid in stations:
                stop_dirs[sid].append((d, i))
    grid = defaultdict(list)
    for sid in stop_dirs:
        lo, la = stations[sid]
        grid[(int(lo // GRID), int(la // GRID))].append(sid)
    for vid, pts in trajs.items():
        # rozdělit na souvislé úseky
        parts, cur = [], [pts[0]]
        for a, b in zip(pts, pts[1:]):
            if b[0] - a[0] > POS_MAX_GAP_S:
                parts.append(cur); cur = []
            cur.append(b)
        parts.append(cur)
        for traj in parts:
            if len(traj) < 3:
                continue
            vis = visits_of(traj, grid)
            per_dir = defaultdict(list)             # směr -> [(t_vjezd, t_výjezd, index)]
            for sid, vv in vis.items():
                for d, i in stop_dirs[sid]:
                    for te, tl in vv:
                        per_dir[d].append((te, tl, i))
            for d, ev in per_dir.items():
                ev.sort()
                ids = order[d]
                for (te1, tl1, i1), (te2, tl2, i2) in zip(ev, ev[1:]):
                    if not (0 < i2 - i1 <= POS_MAX_SKIP + 1):
                        continue
                    # z výchozí zastávky se počítá od odjezdu, jinak průjezd = vjezd do okolí zastávky
                    t1 = tl1 if i1 == 0 else te1
                    segs = list(zip(ids[i1:i2], ids[i1 + 1:i2 + 1]))
                    dur = (te2 - t1) / 60
                    dist = sum(km(a, b) for a, b in segs)
                    if dur <= 0 or dist / (dur / 60) < 3 or dist / (dur / 60) > 70 or dur > 45:
                        pos_dropped += 1
                        continue
                    pos_used += 1
                    w = [weight(d, a, b) for a, b in segs]
                    tot = sum(w)
                    for (a, b), wi in zip(segs, w):
                        obs[(d, a, b)].append(dur * wi / tot)
    print(f"polohy: {len(positions)} snímků, {len(trajs)} vozidel, úseků z poloh {pos_used}, vyřazených {pos_dropped}")

out = defaultdict(dict)
for d, ids in order.items():
    for a, b in zip(ids, ids[1:]):
        o, e = obs.get((d, a, b)), eta.get((d, a, b))
        if o or e:
            out[d][f"{a}>{b}"] = {"obs_min": round(statistics.median(o), 3) if o else None, "n": len(o) if o else 0,
                                  "eta_min": round(statistics.mean(e), 3) if e else None, "eta_n": len(e) if e else 0,
                                  "km": round(km(a, b), 3)}
json.dump(out, open(out_path, "w", encoding="utf-8"), ensure_ascii=False, indent=0)
print(f"vzorků {len(rows)}, vozidel {len(byv)}, použitých intervalů {spans_used}, vyřazených {spans_dropped}")
print(f"úseků se skutečným měřením: {sum(1 for d in out.values() for v in d.values() if v['n'])}, jen s ETA: "
      f"{sum(1 for d in out.values() for v in d.values() if not v['n'] and v['eta_min'] is not None)}")
