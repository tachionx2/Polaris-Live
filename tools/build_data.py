#!/usr/bin/env python3
"""
Dati per Polaris, aggiornati ogni settimana: autovelox e colonnine di ricarica di tutta Europa.
Fonte: OpenStreetMap (© OpenStreetMap contributors, licenza ODbL), letto tramite i server pubblici Overpass.

Risultato nella cartella data/:
  index.json            data, elenco delle celle presenti, conteggi, riquadri non riusciti
  cam/LAT_LON.json      autovelox, una cella per grado:  [id, lat, lon, limite|0, direzione|-1, tipo]
                        tipo: 0 autovelox, 1 velocità media (tutor), 2 semaforo, 3 altro controllo
  ev/LAT_LON.json       colonnine, una cella per grado:   [id, lat, lon, nome, gestore, kW CCS, n CCS, kW CHAdeMO, n CHAdeMO,
                                                           kW Tipo 2, n Tipo 2, punti, tesla 0/1, costo]
                        kW = -1 presa assente, 0 presa presente con potenza non dichiarata
  ev-fast.json          tutte le colonnine rapide (CCS o CHAdeMO) d'Europa in un solo file, stesso formato

Sicurezza: un riquadro che non risponde NON cancella i dati già presenti; se rispondono troppo pochi riquadri non si scrive nulla.
"""
import json, math, os, re, sys, time, urllib.parse, urllib.request, datetime, glob

SERVERS = ["https://overpass-api.de/api/interpreter", "https://overpass.private.coffee/api/interpreter"]
LAT0, LAT1, LON0, LON1 = 34, 72, -25, 45
DLAT, DLON = 4, 5
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data")
UA = "Polaris-Live data builder (github.com/tachionx2/Polaris-Live)"


def overpass(q, tries=5):
    last = None
    for t in range(tries):
        for s in (SERVERS if t % 2 == 0 else SERVERS[::-1]):
            try:
                req = urllib.request.Request(s, data=urllib.parse.urlencode({"data": q}).encode(), headers={"User-Agent": UA})
                with urllib.request.urlopen(req, timeout=400) as r:
                    o = json.loads(r.read().decode("utf-8"))
                els = o.get("elements", [])
                if not els and o.get("remark"):
                    raise RuntimeError("remark: " + o["remark"][:120])
                return els
            except Exception as e:  # noqa
                last = e
                print("   ", s.split("/")[2], "errore:", str(e)[:120], flush=True)
                time.sleep(8 + 12 * t)
    raise last


def pos(e):
    if "lat" in e:
        return e["lat"], e["lon"]
    c = e.get("center")
    return (c["lat"], c["lon"]) if c else None


def maxspeed(raw):
    s = (raw or "").strip()
    if not s:
        return 0
    m = re.match(r"^(\d+)\s*mph$", s)
    if m:
        return int(int(m.group(1)) * 1.609)
    m = re.match(r"^(\d+)", s)
    return int(m.group(1)) if m else 0


def camera(e):
    p = pos(e)
    if not p:
        return None
    t = e.get("tags", {})
    enf = t.get("enforcement", "")
    kind = 1 if enf == "average_speed" else 2 if enf == "traffic_signals" else 0 if (t.get("highway") == "speed_camera" or enf == "maxspeed") else 3
    d = t.get("direction") or t.get("camera:direction") or ""
    try:
        direction = int(round(float(d))) % 360
    except ValueError:
        direction = -1
    # i numeri delle relazioni e dei nodi possono coincidere: le relazioni prendono un numero a parte
    ident = e["id"] if e["type"] == "node" else 9_000_000_000_000 + e["id"]
    return [ident, round(p[0], 5), round(p[1], 5), maxspeed(t.get("maxspeed")), direction, kind]


def num(s):
    if not s:
        return None
    best = None
    for m in re.finditer(r"(\d+(?:[.,]\d+)?)\s*(kw|kva|w)?", s, re.I):
        v = float(m.group(1).replace(",", "."))
        if (m.group(2) or "").lower() == "w" or v > 1000:
            v /= 1000
        if best is None or v > best:
            best = v
    return best if best is not None and 0.5 < best <= 1000 else None


def cnt(s):
    if not s:
        return None
    s = s.strip()
    if s.isdigit():
        return int(s) or None
    return 1 if s == "yes" else None


def charger(e):
    p = pos(e)
    if not p:
        return None
    t = e.get("tags", {})
    if t.get("access") in ("private", "no", "permit", "residents"):
        return None
    if t.get("disused") == "yes" or t.get("abandoned") == "yes" or t.get("disused:amenity") == "charging_station":
        return None
    if t.get("motorcar") == "no" and (t.get("bicycle") == "yes" or t.get("scooter") == "yes"):
        return None
    kw = {"ccs": -1.0, "cha": -1.0, "t2": -1.0}
    n = {"ccs": 0, "cha": 0, "t2": 0}

    def put(k, *keys):
        for key in keys:
            c = cnt(t.get("socket:" + key))
            out = num(t.get("socket:" + key + ":output"))
            if c is None and out is None:
                continue
            kw[k] = max(kw[k], out or 0.0, 0.0)
            n[k] += c or 1

    put("ccs", "type2_combo", "tesla_supercharger_ccs")
    put("cha", "chademo")
    put("t2", "type2", "type2_cable")
    brand = " ".join(t.get(k, "") for k in ("brand", "operator", "network", "name"))
    tesla = "tesla" in brand.lower() or "socket:tesla_supercharger" in t or "socket:tesla_supercharger_ccs" in t
    if tesla and "socket:tesla_supercharger" in t and kw["ccs"] < 0:
        kw["ccs"] = num(t.get("socket:tesla_supercharger:output")) or 0.0
        n["ccs"] = cnt(t.get("socket:tesla_supercharger")) or 1
    whole = num(t.get("charging_station:output")) or num(t.get("maxpower")) or num(t.get("output"))
    if whole is not None:
        for k in ("ccs", "cha", "t2"):
            if kw[k] >= 0:
                if kw[k] <= 0:
                    kw[k] = whole
                break
    op = t.get("operator") or t.get("network") or t.get("brand") or ""
    name = t.get("name") or op
    points = cnt(t.get("capacity")) or sum(n.values()) or 0
    cost = t.get("charge") or ("gratuita" if t.get("fee") == "no" else "")

    def f(v):
        return int(v) if v == int(v) else round(v, 1)

    return [e["type"][0] + str(e["id"]), round(p[0], 5), round(p[1], 5), name[:60], op[:40], f(kw["ccs"]), n["ccs"], f(kw["cha"]), n["cha"],
            f(kw["t2"]), n["t2"], points, 1 if tesla else 0, cost[:40]]


def cell(lat, lon):
    return "%d_%d" % (math.floor(lat), math.floor(lon))


def in_tile(name, la, lo):
    a, b = name.split("_")
    return la <= int(a) < la + DLAT and lo <= int(b) < lo + DLON


def dump(path, rows):
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("[\n" + ",\n".join(json.dumps(r, ensure_ascii=False, separators=(",", ":")) for r in rows) + "\n]\n")


def run(kind, query, convert):
    out_dir = os.path.join(ROOT, kind)
    os.makedirs(out_dir, exist_ok=True)
    tiles = [(la, lo) for la in range(LAT0, LAT1, DLAT) for lo in range(LON0, LON1, DLON)]
    done, failed, new = [], [], {}
    for i, (la, lo) in enumerate(tiles):
        bb = "%d,%d,%d,%d" % (la, lo, la + DLAT, lo + DLON)
        try:
            els = overpass(query.replace("{bb}", bb))
        except Exception as e:  # noqa
            print("%s riquadro %s NON riuscito: %s" % (kind, bb, str(e)[:100]), flush=True)
            failed.append(bb)
            continue
        k = 0
        for e in els:
            r = convert(e)
            if r is None:
                continue
            # ogni elemento nella cella in cui cade, anche se il server lo restituisce da un riquadro vicino
            c = cell(r[1], r[2])
            if not in_tile(c, la, lo):
                continue
            new.setdefault(c, {})[r[0]] = r
            k += 1
        done.append((la, lo))
        print("%s %3d/%d  %s  %d" % (kind, i + 1, len(tiles), bb, k), flush=True)
        time.sleep(2)
    if len(done) < len(tiles) * 0.6:
        print("%s: troppi riquadri non riusciti (%d su %d): i dati esistenti restano come sono" % (kind, len(failed), len(tiles)))
        return None
    # si sostituiscono solo le celle dei riquadri riusciti
    for path in glob.glob(os.path.join(out_dir, "*.json")):
        name = os.path.basename(path)[:-5]
        if name not in new and any(in_tile(name, la, lo) for la, lo in done):
            os.remove(path)
    for name, rows in new.items():
        dump(os.path.join(out_dir, name + ".json"), sorted(rows.values(), key=lambda r: str(r[0])))
    return failed


def summary(kind):
    cells, n = [], 0
    for path in sorted(glob.glob(os.path.join(ROOT, kind, "*.json"))):
        with open(path, encoding="utf-8") as fh:
            rows = json.load(fh)
        if rows:
            cells.append(os.path.basename(path)[:-5])
            n += len(rows)
    return cells, n


def main():
    os.makedirs(ROOT, exist_ok=True)
    which = sys.argv[1:] or ["cam", "ev"]
    failed = {}
    if "cam" in which:
        failed["cam"] = run("cam", '[out:json][timeout:300];(node["highway"="speed_camera"]({bb});node["enforcement"~"maxspeed|average_speed|traffic_signals"]({bb});'
                                   'relation["enforcement"~"maxspeed|average_speed"]({bb}););out body center;', camera)
    if "ev" in which:
        failed["ev"] = run("ev", '[out:json][timeout:300];nwr["amenity"="charging_station"]({bb});out center tags;', charger)
    old = {}
    try:
        with open(os.path.join(ROOT, "index.json"), encoding="utf-8") as fh:
            old = json.load(fh)
    except Exception:  # noqa
        pass
    cam_cells, cam_n = summary("cam")
    ev_cells, ev_n = summary("ev")
    fast = []
    for c in ev_cells:
        with open(os.path.join(ROOT, "ev", c + ".json"), encoding="utf-8") as fh:
            fast += [r for r in json.load(fh) if r[5] >= 0 or r[7] >= 0]
    if fast:
        dump(os.path.join(ROOT, "ev-fast.json"), fast)
    today = datetime.date.today().isoformat()
    index = {
        "v": 1, "date": today, "source": "© OpenStreetMap contributors (ODbL)",
        "cam": {"n": cam_n, "cells": cam_cells, "date": today if failed.get("cam") is not None else old.get("cam", {}).get("date", ""),
                "failed": failed.get("cam") or []},
        "ev": {"n": ev_n, "fast": len(fast), "cells": ev_cells, "date": today if failed.get("ev") is not None else old.get("ev", {}).get("date", ""),
               "failed": failed.get("ev") or []},
    }
    with open(os.path.join(ROOT, "index.json"), "w", encoding="utf-8") as fh:
        json.dump(index, fh, ensure_ascii=False, separators=(",", ":"))
    print("autovelox: %d in %d celle · colonnine: %d in %d celle (rapide %d) · non riusciti: %s" % (cam_n, len(cam_cells), ev_n, len(ev_cells), len(fast), failed))
    if cam_n == 0 and ev_n == 0:
        sys.exit(1)


if __name__ == "__main__":
    main()
