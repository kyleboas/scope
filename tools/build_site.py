"""Build a site for Cloudflare Workers: everything server.py would hold in memory or on disk, as files.

    python3 tools/build_site.py ../vatscope dist [--no-charts]

The Worker (worker/) serves the page and its map files straight from these files (Workers static assets) and
answers /api/live/area, airport, search, procs and charts from the data under _data/, reading only the few
pieces a request needs, so it never holds the whole world's airports at once the way server.py does:

  public/                    the page (index.html and live.html, with the site's SITE), its map files packed at
                             versioned paths, the icons and manifest; _headers keeps the versioned ones for good
  public/_data/airports.json every airport's first nine fields [ident, iata, name, city, country, lat, lon, elev,
                             kind]: what search, the ATC lists and flight plans look airports up in
  public/_data/tiles/LA_LO.json  the airports (with runways, ILS and frequencies) in each 5 x 5 degree square: area() and one()
  public/_data/procs/        index.json [[ICAO, lat, lon]] and ICAO.json, each airport's SIDs, STARs and approaches
  public/_data/charts/       cycle.json and XX.json, the FAA d-TPP charts of the airports whose ident starts XX
  public/_data/aircraft.json livedata/aircraft.json: ICAO type codes and address blocks, for aircraft cards (src/aircraft.ts)

The Worker answers requests for _data/ with a 404: only it reads them (through its ASSETS binding).
"""
import argparse
import json
import math
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
import server  # noqa: E402
from scope import core  # noqa: E402

TILE = 5            # degrees: the Worker's src/data.ts uses the same


def tile(lat, lon):
    return f"{math.floor(lat / TILE)}_{math.floor(lon / TILE)}"


def dump(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, separators=(",", ":"))


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("site", help="the site's directory (its repo checkout, with site.py)")
    ap.add_argument("out", help="where to write it (emptied first)")
    ap.add_argument("--no-charts", action="store_true", help="skip the FAA's chart index (a 16 MB download)")
    args = ap.parse_args()

    server.load(args.site)
    out = os.path.abspath(args.out)
    shutil.rmtree(out, ignore_errors=True)
    pub = os.path.join(out, "public")

    # the page and its files, exactly as server.py serves them
    for path, (body, _gz, _ctype, _etag, _cache) in server.STATIC.items():
        name = "index.html" if path == "/" else "live.html" if path == "/live" else path.lstrip("/")
        p = os.path.join(pub, name)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(body)
    with open(os.path.join(pub, "_headers"), "w") as f:
        f.write("/live/*.bin\n  Cache-Control: " + server.FOREVER + "\n")
    # which versioned file each map file is now, for a page from before a deploy asking for an old one
    dump(os.path.join(pub, "_data", "geo.json"), server.GEO)

    # airports: the index, and the full rows in tiles
    A = server.AIRPORTS
    dump(os.path.join(pub, "_data", "airports.json"), [a[:9] for a in A.all])
    tiles = {}
    for a in A.all:
        tiles.setdefault(tile(a[5], a[6]), []).append(a)
    for k, rows in tiles.items():
        dump(os.path.join(pub, "_data", "tiles", k + ".json"), rows)

    # aircraft types and the countries' address blocks, for sites with real ADS-B traffic (aircraft cards)
    shutil.copyfile(os.path.join(HERE, "livedata", "aircraft.json"), os.path.join(pub, "_data", "aircraft.json"))

    # procedures: where each airport is, and each one's own file
    P = server.PROCS
    dump(os.path.join(pub, "_data", "procs", "index.json"), [[i, la, lo] for i, la, lo in P.where])
    for ident, d in P.by_id.items():
        dump(os.path.join(pub, "_data", "procs", ident + ".json"), d)

    # the FAA's charts for this cycle (the build runs daily, so a new cycle is in by the next day)
    if not args.no_charts:
        tmp = tempfile.mkdtemp()
        os.environ["SCOPE_DIAGRAM_DIR"] = tmp
        d = core.Diagrams(A)
        cyc = d.cycle()
        d.load_index(cyc)
        shutil.rmtree(tmp, ignore_errors=True)
        if d.cyc != cyc:
            raise SystemExit("couldn't read the FAA's chart index for cycle " + cyc)
        shards = {}
        for ident, charts in d.index.items():
            shards.setdefault(ident[:2], {})[ident] = charts
        for k, v in shards.items():
            dump(os.path.join(pub, "_data", "charts", k + ".json"), v)
        dump(os.path.join(pub, "_data", "charts", "cycle.json"), {"cycle": cyc, "base": d.BASE})

    n = sum(len(fs) for _, _, fs in os.walk(pub))
    size = sum(os.path.getsize(os.path.join(r, f)) for r, _, fs in os.walk(pub) for f in fs)
    print(f"{server.SITE['name']}: {n} files, {size / 1e6:.1f} MB in {pub}")


if __name__ == "__main__":
    main()
