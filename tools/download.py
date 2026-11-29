"""Scarica da OpenStreetMap (Overpass API) i dati di San Marino in formato .osm.

Uso: python tools/download.py data_raw/sm.osm
Gira dentro la GitHub Action: lì la rete è libera.
"""
import sys, time, urllib.request, urllib.parse, os

BBOX = "43.888,12.395,43.996,12.525"  # sud, ovest, nord, est
QUERY = f"""
[out:xml][timeout:300][maxsize:536870912][bbox:{BBOX}];
(
  way[highway];
  way[building];
  way[landuse];
  way[natural];
  way[leisure];
  way[amenity];
  way[waterway];
  way[barrier];
  way[historic];
  way[aerialway];
  way[railway];
  way[place];
  way[man_made];
  node[place];
  node[amenity];
  node[historic];
  node[tourism];
  node[aerialway];
  node[leisure];
  node[highway=bus_stop];
  node[public_transport];
  node[shop~"supermarket|mall|car|motorcycle"];
  way[shop~"car|motorcycle"];
  rel[type=multipolygon];
  rel[boundary=administrative][admin_level~"^(2|8)$"]["name"~"San Marino|Borgo Maggiore|Serravalle|Domagnano|Faetano|Fiorentino|Montegiardino|Chiesanuova|Acquaviva"];
);
(._;>;);
out;
"""
ENDPOINTS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
]


def main(out):
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    data = urllib.parse.urlencode({"data": QUERY}).encode()
    for attempt in range(3):
        for url in ENDPOINTS:
            try:
                print("Scarico da", url, flush=True)
                req = urllib.request.Request(url, data=data, headers={"User-Agent": "titano-97-map-builder/1.0"})
                with urllib.request.urlopen(req, timeout=420) as r, open(out, "wb") as f:
                    n = 0
                    while True:
                        b = r.read(1 << 20)
                        if not b:
                            break
                        f.write(b)
                        n += len(b)
                print(f"OK: {n/1e6:.1f} MB", flush=True)
                if n > 1_000_000:
                    return
                print("File troppo piccolo, riprovo", flush=True)
            except Exception as e:  # noqa: BLE001
                print("Errore:", e, flush=True)
        time.sleep(30 * (attempt + 1))
    sys.exit("Impossibile scaricare i dati OSM")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "data_raw/sm.osm")
