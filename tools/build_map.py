"""Trasforma i dati OpenStreetMap di San Marino nella mappa a tessere di Titano '97.

Uso: python tools/build_map.py data_raw/sm.osm data

Scrive in data/:
  t.bin.gz  tipo di tessera (uint8)        vedi TIPI qui sotto
  h.bin.gz  piani (bit 0-3) + stile (bit 4-7) degli edifici (uint8)
  s.bin.gz  id della via (uint16, 0 = senza nome)
  z.bin.gz  castello (uint8, 0 = fuori)
  meta.json dimensioni, proiezione, nomi di vie e castelli, luoghi
"""
import sys, os, json, gzip, math, re, hashlib
import numpy as np
from scipy import ndimage as ndi
from PIL import Image, ImageDraw
import osmium

# Tipi di tessera (devono combaciare con index.html)
G, R, S, B, T, K, P, WT, Q, F, FARM, WATER, PARK, WOOD, WALL, DIRT, URB, GARD, CEM = range(19)

MPT = 12.0  # metri per tessera (mappa compatta: distanze dimezzate)
LON0, LON1, LAT0, LAT1 = 12.395, 12.525, 43.888, 43.996
COSL = math.cos(math.radians((LAT0 + LAT1) / 2))
W = int((LON1 - LON0) * COSL * 111320 / MPT)
H = int((LAT1 - LAT0) * 110540 / MPT)
SS = 3  # sovracampionamento per i poligoni


def proj(lon, lat):
    return ((lon - LON0) * COSL * 111320 / MPT, (LAT1 - lat) * 110540 / MPT)


def hnum(s):
    return int(hashlib.md5(str(s).encode()).hexdigest()[:8], 16)


CASTELLI = ["Città di San Marino", "Borgo Maggiore", "Serravalle", "Domagnano", "Faetano",
            "Fiorentino", "Montegiardino", "Chiesanuova", "Acquaviva"]

# larghezze in tessere (6 m l'una): più larghe del vero per rendere le strade guidabili
ROAD_W = {"motorway": 6, "trunk": 6, "primary": 5, "secondary": 5, "tertiary": 4,
          "motorway_link": 3, "trunk_link": 3, "primary_link": 3, "secondary_link": 3, "tertiary_link": 3,
          "unclassified": 3, "residential": 3, "living_street": 3, "road": 3, "service": 2, "busway": 3}
PATHS = {"footway", "path", "steps", "cycleway", "bridleway", "corridor"}


class Raccolta(osmium.SimpleHandler):
    def __init__(self):
        super().__init__()
        self.roads, self.lines, self.polys, self.blds, self.pois, self.zones, self.border = [], [], [], [], [], [], []
        self.places, self.funivia = [], []
        self.graph = []

    def node(self, n):
        t = n.tags
        name = t.get("name")
        if not n.location.valid():
            return
        x, y = proj(n.location.lon, n.location.lat)
        if "place" in t and name and t["place"] in ("town", "village", "hamlet", "suburb", "neighbourhood", "quarter", "locality", "isolated_dwelling"):
            self.places.append([name, round(x, 1), round(y, 1), t["place"]])
        k = kind(t)
        if k:
            self.pois.append({"n": name or "", "k": k, "x": round(x, 1), "y": round(y, 1)})

    def way(self, w):
        t = w.tags
        try:
            pts = [proj(n.lon, n.lat) for n in w.nodes if n.location.valid()]
            refs = [n.ref for n in w.nodes if n.location.valid()]
        except osmium.InvalidLocationError:
            return
        if len(pts) < 2:
            return
        hw = t.get("highway")
        if hw and t.get("area") != "yes":
            self.roads.append((hw, pts, t.get("name", ""), t.get("tunnel", "no") != "no", t.get("surface", "")))
            if hw in ROAD_W:
                ow = 1 if (t.get("oneway") in ("yes", "1", "true") or t.get("junction") in ("roundabout", "circular")) else (-1 if t.get("oneway") == "-1" else 0)
                self.graph.append((refs, pts, ROAD_W[hw], ow))
        if t.get("natural") == "cliff":
            self.lines.append(("cliff", pts))
        if t.get("barrier") in ("city_wall", "wall") or t.get("historic") in ("citywalls", "city_walls"):
            if t.get("barrier") == "city_wall" or t.get("historic") in ("citywalls", "city_walls"):
                self.lines.append(("citywall", pts))
        if t.get("waterway") in ("river", "stream", "canal"):
            self.lines.append(("river" if t["waterway"] == "river" else "stream", pts))
        if t.get("aerialway") in ("cable_car", "gondola"):
            self.funivia.append([[round(a, 1), round(b, 1)] for a, b in pts])
        if t.get("railway") in ("abandoned", "disused", "rail", "narrow_gauge") and t.get("tunnel", "no") == "no":
            self.lines.append(("rail", pts))

    def area(self, a):
        t = a.tags
        rings = []
        try:
            for outer in a.outer_rings():
                o = [proj(n.lon, n.lat) for n in outer]
                inn = [[proj(n.lon, n.lat) for n in inner] for inner in a.inner_rings(outer)]
                rings.append((o, inn))
        except osmium.InvalidLocationError:
            return
        if not rings:
            return
        name = t.get("name", "")
        cx = sum(p[0] for p in rings[0][0]) / len(rings[0][0])
        cy = sum(p[1] for p in rings[0][0]) / len(rings[0][0])
        if t.get("boundary") == "administrative":
            lvl = t.get("admin_level")
            if lvl == "2" and t.get("ISO3166-1") == "SM":
                self.border = [[[round(x, 1), round(y, 1)] for x, y in o] for o, _ in rings]
            elif lvl == "8" and name in CASTELLI:
                self.zones.append((name, rings))
            return
        k = kind(t)
        if k:
            self.pois.append({"n": name, "k": k, "x": round(cx, 1), "y": round(cy, 1)})
        if "building" in t and t.get("building") not in ("no", "roof") and t.get("location") != "underground":
            self.blds.append((rings, building_style(t, a.orig_id(), cx, cy), name))
            return
        code = land_code(t)
        if code is not None:
            self.polys.append((code[0], code[1], rings))


def kind(t):
    a = t.get("amenity")
    if a in ("hospital", "police", "fuel", "townhall", "bus_station", "parking", "pharmacy", "bar", "restaurant", "cafe", "fast_food", "pub", "ice_cream", "biergarten", "place_of_worship", "fire_station", "bank"):
        return a
    if t.get("healthcare") == "hospital":
        return "hospital"
    h = t.get("historic")
    if h in ("castle", "fort", "tower", "monument", "city_gate"):
        return h
    if t.get("man_made") == "tower" and t.get("tower:type") in ("defensive", None):
        return "tower"
    if t.get("tourism") in ("attraction", "viewpoint", "museum", "hotel"):
        return t["tourism"]
    if t.get("leisure") == "stadium":
        return "stadium"
    if t.get("aerialway") == "station":
        return "aerialway"
    if t.get("public_transport") == "station" or t.get("highway") == "bus_stop":
        return "bus"
    if t.get("shop") in ("car", "motorcycle", "car_repair") and t.get("shop") != "car_repair":
        return "dealer"
    if t.get("shop") in ("supermarket", "mall", "department_store"):
        return "shop"
    if t.get("office") == "government" or t.get("government"):
        return "government"
    return None


def land_code(t):
    """(priorità, tipo) per le aree di terreno"""
    lu, nat, le, am = t.get("landuse"), t.get("natural"), t.get("leisure"), t.get("amenity")
    if nat == "water" or lu in ("reservoir", "basin") or t.get("waterway") == "riverbank":
        return (60, WATER)
    if nat in ("bare_rock", "scree", "cliff", "stone"):
        return (55, K)
    if t.get("highway") in ("pedestrian", "footway") and t.get("area") == "yes" or t.get("place") == "square":
        return (70, Q)
    if am == "parking" and t.get("parking") not in ("underground", "multi-storey"):
        return (65, PARK)
    if le in ("pitch", "stadium", "track", "sports_centre"):
        return (50, F)
    if le in ("park", "garden", "playground") or lu in ("recreation_ground", "village_green"):
        return (40, GARD)
    if lu == "cemetery" or am == "grave_yard":
        return (45, CEM)
    if nat in ("wood", "scrub", "heath") or lu in ("forest",):
        return (20, WOOD)
    if lu in ("farmland", "orchard", "vineyard", "allotments", "plant_nursery"):
        return (15, FARM)
    if lu in ("meadow", "grass") or nat in ("grassland",):
        return (16, G)
    if lu in ("residential", "commercial", "retail", "industrial", "construction", "railway", "garages") or am in ("school", "university", "hospital", "college"):
        return (30, URB)
    return None


# stili tetto: 0-2 coppi, 3 ghiaia grigia, 4 bianco piatto, 5-6 pietra, 7 capannone, 8 chiesa, 15 torre
def building_style(t, oid, cx, cy):
    b = t.get("building", "yes")
    lv = t.get("building:levels")
    levels = None
    try:
        if lv:
            levels = int(float(lv.split(";")[0]))
        elif t.get("height"):
            levels = int(float(re.sub(r"[^0-9.]", "", t["height"]) or 0) / 3.2)
    except ValueError:
        levels = None
    hsh = hnum(oid)
    name = (t.get("name") or "").lower()
    torre = any(x in name for x in ("guaita", "cesta", "montale", "torre")) or t.get("historic") in ("castle", "fort", "tower") or t.get("man_made") == "tower"
    if torre:
        return (max(levels or 0, 6) if levels is None or levels < 6 else min(levels, 12), 15)
    if b in ("church", "chapel", "cathedral", "basilica") or t.get("amenity") == "place_of_worship":
        return (levels or 4, 8)
    if b in ("industrial", "warehouse", "factory", "hangar", "manufacture"):
        return (levels or 2, 7)
    if b in ("apartments", "commercial", "office", "retail", "hotel", "hospital", "public", "civic", "government", "school"):
        st = 3 + hsh % 2
        return (levels or (3 + hsh % 3), st)
    if b in ("garage", "garages", "shed", "hut", "carport", "kiosk", "greenhouse"):
        return (1, 3 if hsh % 2 else 0)
    return (levels or (2 + hsh % 2), hsh % 3)


def main(src, out):
    os.makedirs(out, exist_ok=True)
    h = Raccolta()
    h.apply_file(src, locations=True, idx="flex_mem")
    print(f"Mappa {W}x{H} tessere — vie {len(h.roads)}, edifici {len(h.blds)}, aree {len(h.polys)}, castelli {len(h.zones)}, luoghi {len(h.pois)}", flush=True)

    sw, sh = W * SS, H * SS
    img = Image.new("L", (sw, sh), G)
    d = ImageDraw.Draw(img)

    def poly(drawer, rings, v, scale=SS, hole=None):
        for o, inn in rings:
            if len(o) >= 3:
                drawer.polygon([(x * scale, y * scale) for x, y in o], fill=v)
            for i in inn:
                if len(i) >= 3:
                    drawer.polygon([(x * scale, y * scale) for x, y in i], fill=hole if hole is not None else G)

    # terreni per priorità
    for pr, code, rings in sorted(h.polys, key=lambda p: p[0]):
        poly(d, rings, code, hole=None if code not in (URB,) else URB)
    # fiumi, falesie
    for k, pts in h.lines:
        sp = [(x * SS, y * SS) for x, y in pts]
        if k == "river":
            d.line(sp, fill=WATER, width=3 * SS)
        elif k == "stream":
            d.line(sp, fill=WATER, width=SS)
        elif k == "cliff":
            d.line(sp, fill=K, width=2 * SS)
    # edifici (su immagine a parte con piani+stile)
    himg = Image.new("L", (sw, sh), 0)
    hd = ImageDraw.Draw(himg)
    for rings, (lv, st), name in h.blds:
        v = (min(max(lv, 1), 15)) | (st << 4)
        poly(d, rings, B, hole=G)
        poly(hd, rings, v, hole=0)
    for k, pts in h.lines:
        if k == "citywall":
            sp = [(x * SS, y * SS) for x, y in pts]
            d.line(sp, fill=WALL, width=SS)
            hd.line(sp, fill=2 | (6 << 4), width=SS)
    # riduco a risoluzione di gioco (moda dei campioni ~ prendo il centro)
    full = np.array(img)[:H * SS, :W * SS]
    t = full[SS // 2::SS, SS // 2::SS][:H, :W].copy()
    # gli edifici piccoli non devono sparire: basta che coprano 2 campioni su 9
    blk = (full == B).reshape(H, SS, W, SS).sum(axis=(1, 3))
    t[(blk >= 2) & (t != WATER)] = B
    hfull = np.array(himg)[:H * SS, :W * SS].reshape(H, SS, W, SS)
    hh = hfull.max(axis=(1, 3)).copy()

    # strade a risoluzione piena
    rimg = Image.fromarray(t)
    rd = ImageDraw.Draw(rimg)
    simg = Image.new("I", (W, H), 0)
    sd = ImageDraw.Draw(simg)
    streets = [""]
    sid = {}

    def street_id(n):
        if not n:
            return 0
        if n not in sid:
            sid[n] = len(streets)
            streets.append(n)
        return sid[n]

    def line(drawer, pts, v, w):
        if w <= 1:
            drawer.line(pts, fill=v, width=1)
        else:
            drawer.line(pts, fill=v, width=w, joint="curve")
            for x, y in (pts[0], pts[-1]):
                r = (w - 1) / 2
                drawer.ellipse([x - r, y - r, x + r, y + r], fill=v)

    order = []
    for hw, pts, name, tunnel, surf in h.roads:
        if hw in PATHS:
            order.append((0, P, 1, pts, name))
        elif hw == "track":
            order.append((1, DIRT, 2, pts, name))
        elif hw == "pedestrian":
            order.append((2, Q, 3, pts, name))
        elif hw in ROAD_W:
            order.append((3 + ROAD_W[hw], R, ROAD_W[hw], pts, name))
    # strade disegnate ad alta risoluzione (3x) e poi ridotte: bordi dritti, niente buchi
    RS = 3
    masks = {}
    for v in (P, DIRT, Q, R):
        masks[v] = Image.new("L", (W * RS, H * RS), 0)
    mdraw = {v: ImageDraw.Draw(m) for v, m in masks.items()}
    for pr, v, w, pts, name in sorted(order, key=lambda o: o[0]):
        sp = [(x * RS, y * RS) for x, y in pts]
        ww = max(1, int(round(w * RS)))
        mdraw[v].line(sp, fill=255, width=ww, joint="curve")
        r = ww / 2
        for x, y in (sp[0], sp[-1]):
            mdraw[v].ellipse([x - r, y - r, x + r, y + r], fill=255)
        if v in (R, Q, DIRT) and name:
            line(sd, pts, street_id(name), w)
    t = np.array(rimg)
    for v in (P, DIRT, Q, R):
        cov = (np.array(masks[v]) > 0).reshape(H, RS, W, RS).sum(axis=(1, 3))
        thr = 1 if v == P else 4
        sel = cov >= thr
        if v == R:
            # chiusura morfologica: unisce i pezzi spezzati e toglie i dentini
            sel = ndi.binary_closing(sel, structure=np.ones((3, 3)), iterations=1, border_value=0)
            # buchi piccoli (spiazzi erbosi chiusi dalla strada) diventano strada, edifici esclusi
            lab, n = ndi.label(~sel)
            if n:
                sizes = ndi.sum(np.ones_like(lab), lab, index=np.arange(1, n + 1))
                small = np.zeros(n + 1, bool)
                small[1:] = sizes <= 30
                edge = np.unique(np.concatenate([lab[0], lab[-1], lab[:, 0], lab[:, -1]]))
                small[edge] = False
                hasb = np.zeros(n + 1, bool)
                hasb[np.unique(lab[(t == B) | (t == WATER)])] = True
                fill = small & ~hasb
                fill[0] = False
                sel |= fill[lab]
        t[sel] = v
    # le vie con nome seguono la strada allargata
    s_full = np.array(simg)
    grow = ndi.grey_dilation(s_full, size=(3, 3))
    s_fix = np.where((s_full == 0) & np.isin(t, [R, Q, DIRT]), grow, s_full)
    simg = Image.fromarray(s_fix.astype(np.int32))
    s = np.array(simg).astype(np.uint16)
    hh[(t != B) & (t != WALL)] = 0

    # marciapiedi: accanto alle strade in zone abitate
    road = (t == R)
    near = np.zeros_like(road)
    near[1:, :] |= road[:-1, :]; near[:-1, :] |= road[1:, :]; near[:, 1:] |= road[:, :-1]; near[:, :-1] |= road[:, 1:]
    bld = (t == B)
    bb = bld.copy()
    for _ in range(3):
        n2 = bb.copy()
        n2[1:, :] |= bb[:-1, :]; n2[:-1, :] |= bb[1:, :]; n2[:, 1:] |= bb[:, :-1]; n2[:, :-1] |= bb[:, 1:]
        bb = n2
    urban = (t == URB) | bb
    side = near & urban & np.isin(t, [G, URB, GARD, FARM, WOOD, PARK, F])
    t[side] = S

    # alberi: boschi fitti, qualche albero in giardini e campagna
    rnd = np.random.default_rng(1997).random((H, W))
    t[(t == WOOD) & (rnd < 0.42)] = T
    t[(t == GARD) & (rnd < 0.10)] = T
    t[(t == G) & (rnd < 0.012)] = T
    t[(t == CEM) & (rnd < 0.06)] = T
    # niente alberi addosso alle strade
    t[(t == T) & near] = WOOD

    # castelli
    zimg = Image.new("L", (W, H), 0)
    zd = ImageDraw.Draw(zimg)
    znames = []
    for name, rings in h.zones:
        if name in znames:
            continue
        znames.append(name)
        poly(zd, rings, len(znames), scale=1, hole=0)
    z = np.array(zimg)

    # pensiline Smuvi: 3 per castello, ben distanziate, sul marciapiede accanto alla strada
    smuvi = []
    roadn = np.zeros_like(t, dtype=bool)
    rr_ = (t == R)
    roadn[1:, :] |= rr_[:-1, :]; roadn[:-1, :] |= rr_[1:, :]; roadn[:, 1:] |= rr_[:, :-1]; roadn[:, :-1] |= rr_[:, 1:]
    curb = ((t == S) | (t == Q) | (t == URB) | (t == G)) & roadn
    busp = [(p["x"], p["y"]) for p in h.pois if p["k"] == "bus"]
    for zi, zname in enumerate(znames, start=1):
        ys, xs = np.nonzero(curb & (z == zi))
        if len(xs) == 0:
            continue
        pts = np.stack([xs, ys], 1).astype(float)
        cand = [(x, y) for x, y in busp if 0 <= int(y) < H and 0 <= int(x) < W and z[int(y), int(x)] == zi]
        cy, cx = ys.mean(), xs.mean()
        chosen = []
        start = min(cand, key=lambda q: (q[0] - cx) ** 2 + (q[1] - cy) ** 2) if cand else (cx, cy)
        target = [start]
        for k in range(3):
            if k == 0:
                d = ((pts[:, 0] - target[0][0]) ** 2 + (pts[:, 1] - target[0][1]) ** 2)
                i = int(d.argmin())
            else:
                d = np.min([((pts[:, 0] - c[0]) ** 2 + (pts[:, 1] - c[1]) ** 2) for c in chosen], axis=0)
                # tra i punti lontani preferisco quelli vicini a una fermata vera
                i = int(d.argmax())
                far = d > d[i] * 0.55
                if cand and far.any():
                    idx = np.nonzero(far)[0]
                    best = min(idx, key=lambda j: min((pts[j, 0] - q[0]) ** 2 + (pts[j, 1] - q[1]) ** 2 for q in cand))
                    i = int(best)
            x, y = int(pts[i, 0]), int(pts[i, 1])
            chosen.append((x, y))
            nm = ""
            for r in range(1, 6):
                win = s[max(0, y - r):y + r + 1, max(0, x - r):x + r + 1]
                nz = win[win > 0]
                if nz.size:
                    nm = streets[int(np.bincount(nz).argmax())]
                    break
            smuvi.append([x, y, nm, zname])
    print("Pensiline Smuvi:", len(smuvi), flush=True)

    def save(arr, fn):
        with gzip.open(os.path.join(out, fn), "wb", compresslevel=9) as f:
            f.write(np.ascontiguousarray(arr).tobytes())

    save(t.astype(np.uint8), "t.bin.gz")
    save(hh.astype(np.uint8), "h.bin.gz")
    save(s.astype("<u2"), "s.bin.gz")
    save(z.astype(np.uint8), "z.bin.gz")

    # luoghi: tengo i più utili
    pois = [p for p in h.pois if p["k"] not in ("bar", "restaurant", "cafe", "fast_food", "pub", "ice_cream", "biergarten", "parking") or p["n"]]
    border = [[[round(x, 1), round(y, 1)] for x, y in ring[::3]] for ring in h.border] if h.border else []
    # grafo stradale per far seguire le strade alle auto
    use = {}
    for refs, pts, w, ow in h.graph:
        for k, r in enumerate(refs):
            use[r] = use.get(r, 0) + (2 if k in (0, len(refs) - 1) else 1)
    nid, nodes, edges = {}, [], []

    def node(r, p):
        if r not in nid:
            nid[r] = len(nodes)
            nodes.append(p)
        return nid[r]
    for refs, pts, w, ow in h.graph:
        if ow == -1:
            refs, pts, ow = refs[::-1], pts[::-1], 1
        start = 0
        for k in range(1, len(refs)):
            if use.get(refs[k], 0) > 1 or k == len(refs) - 1:
                seg = pts[start:k + 1]
                if len(seg) >= 2:
                    edges.append([node(refs[start], pts[start]), node(refs[k], pts[k]), w, ow,
                                  [round(c, 1) for p in seg for c in p]])
                start = k
    with gzip.open(os.path.join(out, "roads.json.gz"), "wt", encoding="utf-8", compresslevel=9) as f:
        json.dump({"n": [round(c, 1) for p in nodes for c in p], "e": edges}, f, separators=(",", ":"))
    print(f"Grafo: {len(nodes)} incroci, {len(edges)} tratti", flush=True)

    meta = {"W": W, "H": H, "mpt": MPT, "lon0": LON0, "lat1": LAT1, "cosl": COSL,
            "streets": streets, "zones": znames, "places": h.places, "pois": pois,
            "funivia": h.funivia, "border": border, "smuvi": smuvi,
            "fonte": "© OpenStreetMap contributors, ODbL"}
    with open(os.path.join(out, "meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, separators=(",", ":"))
    counts = {k: int((t == v).sum()) for k, v in [("strada", R), ("marciapiede", S), ("edificio", B), ("albero", T), ("roccia", K), ("sentiero", P), ("piazza", Q), ("acqua", WATER)]}
    print("Tessere:", counts, "vie con nome:", len(streets) - 1, flush=True)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "data_raw/sm.osm", sys.argv[2] if len(sys.argv) > 2 else "data")
