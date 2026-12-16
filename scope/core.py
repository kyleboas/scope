"""The shared scope core: geometry, airports and runways (OurAirports) with their ILS (Robin Peel's navaids), US
procedures (FAA CIFP) and airport ground maps (OpenStreetMap). Every site (livescope, infinitescope, ...) uses these;
a site's own traffic code lives in its own repo.
"""
import bisect
import gzip
import heapq
import json
import math
import os
import shutil
import threading
import time
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))     # the repo root
R_NM = 3440.065


def gc_nm(lat1, lon1, lat2, lon2):
    p1, p2, dl = math.radians(lat1), math.radians(lat2), math.radians(lon2 - lon1)
    h = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * R_NM * math.asin(min(1.0, math.sqrt(h)))


def gc_brg(lat1, lon1, lat2, lon2):
    p1, p2, dl = math.radians(lat1), math.radians(lat2), math.radians(lon2 - lon1)
    return (math.degrees(math.atan2(math.sin(dl) * math.cos(p2), math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl))) + 360) % 360


def gc_dest(lat, lon, brg, nm):
    p1, l1, th, dr = math.radians(lat), math.radians(lon), math.radians(brg), nm / R_NM
    p2 = math.asin(math.sin(p1) * math.cos(dr) + math.cos(p1) * math.sin(dr) * math.cos(th))
    l2 = l1 + math.atan2(math.sin(th) * math.sin(dr) * math.cos(p1), math.cos(dr) - math.sin(p1) * math.sin(p2))
    return math.degrees(p2), (math.degrees(l2) + 540) % 360 - 180



class Airports:
    """[ident, iata, name, city, country, lat, lon, elev, kind L/M/S/W, runways[[le, he, lat1, lon1, lat2, lon2, width_ft,
    le_loc, he_loc]], frequencies[[type, description, mhz]]]. A runway end's localizer (livedata/ils.json, from
    tools/build_ils.py) is [kind ILS/LOC/LDA/SDF/IGS, ident, mhz, course true, lat, lon, glideslope deg or 0], or None."""
    def __init__(self):
        path = os.path.join(HERE, "livedata", "airports.json")
        self.all = json.load(open(path, encoding="utf-8")) if os.path.exists(path) else []
        path = os.path.join(HERE, "livedata", "ils.json")
        ils = json.load(open(path, encoding="utf-8")) if os.path.exists(path) else {}
        for a in self.all:
            ends = ils.get(a[0])
            if ends:
                for r in a[9]:
                    r[7:] = [ends.get(r[0]), ends.get(r[1])]
        self.major = [a[:9] for a in self.all if a[8] in "LM"]
        self.by_id = {a[0].upper(): a for a in self.all}
        self.index()

    def area(self, lat, lon, nm):
        nm = min(nm, 150)
        dlat = nm / 60
        dlon = nm / (60 * max(0.05, math.cos(math.radians(lat))))
        out = []
        for a in self.all:
            if abs(a[5] - lat) > dlat or abs(((a[6] - lon + 540) % 360) - 180) > dlon:
                continue
            d = gc_nm(lat, lon, a[5], a[6])
            if d <= nm:
                out.append((("LMSW".index(a[8]), d), a))
        out.sort(key=lambda t: t[0])
        return [a[:10] for _, a in out[:600]]

    def one(self, ident):
        return self.by_id.get(ident.strip().upper())

    def index(self):
        """What search() looks in, built once: the codes, the idents sorted (a prefix is a bisect range) and the
        names and cities of each kind in one string (a substring is str.find), so a search is a few C-speed passes
        instead of a Python loop over 50,000 airports (which took seconds on a busy server for a one-letter query)."""
        self.codes, self.kinds = {}, {}
        for i, a in enumerate(self.all):
            for c in {a[0].upper(), (a[1] or "").upper()} - {""}:
                self.codes.setdefault(c, []).append(i)
        for k in "LMSW":
            idx = [i for i, a in enumerate(self.all) if a[8] == k]
            ids = sorted((self.all[i][0].upper(), i) for i in idx)
            starts, parts, n = [], [], 0
            for i in idx:
                t = self.all[i][2].upper() + "\x01" + (self.all[i][3] or "").upper() + "\x00"
                starts.append(n)
                parts.append(t)
                n += len(t)
            self.kinds[k] = ([t[0] for t in ids], [t[1] for t in ids], "".join(parts), starts, idx)

    def search(self, q, n=15):
        """Airports by code or name, best first: an exact ident or IATA code, then idents starting with it, then
        names or cities holding it; each of those large ones first, in the airports' own order."""
        q = q.strip().upper().replace("\x00", "").replace("\x01", "")
        if not q:
            return []
        kind = lambda i: "LMSW".index(self.all[i][8])   # noqa: E731
        out = sorted(self.codes.get(q, []), key=lambda i: (kind(i), i))[:n]
        seen = set(out)
        for k in "LMSW":                                # idents starting with it
            if len(out) >= n:
                break
            ids, pos, _, _, _ = self.kinds[k]
            lo = bisect.bisect_left(ids, q)
            hi = bisect.bisect_left(ids, q + "\uffff", lo)
            out += heapq.nsmallest(n - len(out), (i for i in pos[lo:hi] if i not in seen))
            seen.update(out)
        for k in "LMSW":                                # names and cities holding it
            _, _, text, starts, idx = self.kinds[k]
            at = 0
            while len(out) < n:
                at = text.find(q, at)
                if at < 0:
                    break
                j = bisect.bisect_right(starts, at) - 1
                at = starts[j + 1] if j + 1 < len(starts) else len(text)
                if idx[j] not in seen:
                    seen.add(idx[j])
                    out.append(idx[j])
        return [self.all[i][:9] for i in out]



class Ground:
    """Airport ground maps (taxiways with their letters, taxilanes, aprons, terminals, gates, hold lines) from
    OpenStreetMap through the Overpass API (ODbL), fetched the first time someone looks at an airport (one
    query at a time; they take up to a minute) and kept in livedata/ground/ for good: after 30 days the old
    copy is still served while a fresh one is fetched behind it, so an airport is only ever waited on once."""
    URL = "https://overpass-api.de/api/interpreter"
    KINDS = "taxiway|taxilane|apron|terminal|parking_position|holding_position"
    TTL = 30 * 86400

    def __init__(self, airports):
        self.airports = airports
        self.dir = os.environ.get("SCOPE_GROUND_DIR") or os.path.join(HERE, "livedata", "ground")
        self.lock = threading.Lock()
        self.queue, self.failed = [], {}
        self.wake = threading.Event()
        threading.Thread(target=self.worker, daemon=True).start()

    def path(self, ident):
        return os.path.join(self.dir, ident + ".json.gz")

    def query(self, sel):
        q = f'[out:json][timeout:90];{sel}(nwr{{AREA}}["aeroway"~"^({self.KINDS})$"];);out geom;'
        return q

    def overpass(self, q):
        data = urllib.parse.urlencode({"data": q}).encode()
        req = urllib.request.Request(self.URL, data=data, headers={"User-Agent": "scope/1 (+https://github.com/kyleboas/scope)"})
        with urllib.request.urlopen(req, timeout=120) as r:
            return json.load(r).get("elements") or []

    def build(self, ident):
        a = self.airports.by_id.get(ident)
        if not a:
            return None
        els = self.overpass(self.query(f'area["icao"="{ident}"]["aeroway"="aerodrome"]->.a;').replace("{AREA}", "(area.a)"))
        if not els:
            els = self.overpass(self.query("").replace("{AREA}", f"(around:3500,{a[5]},{a[6]})"))
        r5 = lambda g: [[round(p["lat"], 5), round(p["lon"], 5)] for p in g if p]   # noqa: E731
        out = {"tw": [], "tl": [], "ap": [], "tm": [], "pp": [], "hp": []}
        for e in els:
            t = e.get("tags") or {}
            k = t.get("aeroway")
            ref = t.get("ref") or t.get("name") or ""
            if e["type"] == "node":
                if k == "parking_position":
                    out["pp"].append([ref, round(e["lat"], 5), round(e["lon"], 5)])
                continue
            if e["type"] == "way":
                rings = [r5(e.get("geometry") or [])]
            else:                                   # multipolygon relation: its outer rings
                rings = [r5(m.get("geometry") or []) for m in e.get("members") or [] if m.get("role") in ("outer", "") and m.get("type") == "way"]
            for g in rings:
                if len(g) < 2:
                    continue
                if k == "taxiway":
                    out["tw"].append([ref, g])
                elif k == "taxilane":
                    out["tl"].append([ref, g])
                elif k == "apron":
                    out["ap"].append(g)
                elif k == "terminal":
                    out["tm"].append([t.get("name") or "", g])
                elif k == "holding_position":
                    out["hp"].append(g)
                elif k == "parking_position":
                    c = g[len(g) // 2]
                    out["pp"].append([ref, c[0], c[1]])
        return out

    def worker(self):
        while True:
            self.wake.wait()
            with self.lock:
                ident = self.queue[0] if self.queue else None
                if ident is None:
                    self.wake.clear()
                    continue
            try:
                g = self.build(ident)
                if g is not None:
                    os.makedirs(self.dir, exist_ok=True)
                    tmp = self.path(ident) + ".tmp"
                    with open(tmp, "wb") as f:
                        f.write(gzip.compress(json.dumps(g, separators=(",", ":")).encode(), 6))
                    os.replace(tmp, self.path(ident))
            except Exception:  # noqa: BLE001 - Overpass busy or down: try again later
                self.failed[ident] = time.time()
            with self.lock:
                self.queue.remove(ident)
            time.sleep(2)

    def get(self, ident):
        """(gzipped json, None) when we have it, else (None, state) and it's queued"""
        ident = ident.strip().upper()
        if ident not in self.airports.by_id:
            return None, "unknown"
        p = self.path(ident)
        if os.path.exists(p):
            if time.time() - os.path.getmtime(p) >= self.TTL:
                self.ask(ident)                     # old: refresh it behind the copy we have
            with open(p, "rb") as f:
                return f.read(), None
        return None, self.ask(ident)

    def ask(self, ident):
        with self.lock:
            if time.time() - self.failed.get(ident, 0) < 600:
                return "failed"
            if ident not in self.queue:
                if len(self.queue) >= 20:
                    return "busy"
                self.queue.append(ident)
                self.wake.set()
            return "pending"


class Diagrams:
    """FAA airport diagrams (d-TPP, U.S. Government work): the current cycle's PDF for an airport, from aeronav.faa.gov (which
    sends no CORS headers, so the page gets them through here). The cycle's index (its d-TPP metafile, 16 MB) is read once a
    cycle in the background; the PDFs are kept on disk until the cycle ends. The page places the diagram on the map itself."""
    BASE = "https://aeronav.faa.gov/d-tpp/"
    EPOCH = (2026, 10, 29)            # cycle 2611 took effect on this day at 0901Z; they run 28 days

    def __init__(self, airports):
        self.airports = airports
        g = os.environ.get("SCOPE_GROUND_DIR")
        self.dir = os.environ.get("SCOPE_DIAGRAM_DIR") or (os.path.join(g, "diagrams") if g else os.path.join(HERE, "livedata", "diagrams"))
        self.lock = threading.Lock()
        self.cyc, self.index, self.loading, self.failed = None, {}, False, 0

    @classmethod
    def cycle(cls, now=None):
        """the d-TPP cycle in effect: 'YYNN', the NNth to take effect in 20YY"""
        import datetime as dt
        now = now or dt.datetime.now(dt.timezone.utc)
        t0 = dt.datetime(*cls.EPOCH, 9, 1, tzinfo=dt.timezone.utc)
        eff = t0 + dt.timedelta(days=28 * ((now - t0) // dt.timedelta(days=28)))
        n = 1 + (eff.timetuple().tm_yday - 1) // 28
        return f"{eff.year % 100:02d}{n:02d}"

    def load_index(self, cyc):
        path = os.path.join(self.dir, cyc + ".charts.json")
        try:
            if not os.path.exists(path):
                import xml.etree.ElementTree as ET
                req = urllib.request.Request(f"{self.BASE}{cyc}/xml_data/d-TPP_Metafile.xml", headers={"User-Agent": "scope/1 (+https://github.com/kyleboas/scope)"})
                index = {}
                with urllib.request.urlopen(req, timeout=120) as r:
                    ident = None
                    for ev, el in ET.iterparse(r, events=("start", "end")):
                        if ev == "start" and el.tag == "airport_name":
                            ident = (el.get("icao_ident") or el.get("apt_ident") or "").upper()
                        elif ev == "end" and el.tag == "record":
                            pdf = el.findtext("pdf_name") or ""
                            if ident and el.findtext("useraction") != "D" and pdf.upper().endswith(".PDF") and "/" not in pdf:
                                index.setdefault(ident, []).append([el.findtext("chart_code") or "", (el.findtext("chart_name") or "").strip(), pdf])
                            el.clear()
                        elif ev == "end" and el.tag == "airport_name":
                            el.clear()
                os.makedirs(self.dir, exist_ok=True)
                with open(path + ".tmp", "w") as f:
                    json.dump(index, f)
                os.replace(path + ".tmp", path)
                for n in os.listdir(self.dir):                  # earlier cycles' index and PDFs
                    if n not in (cyc, cyc + ".charts.json"):
                        p = os.path.join(self.dir, n)
                        shutil.rmtree(p, ignore_errors=True) if os.path.isdir(p) else os.remove(p)
            with open(path) as f:
                index = json.load(f)
            with self.lock:
                self.cyc, self.index = cyc, index
        except Exception:  # noqa: BLE001 - FAA down or the cycle not posted yet: try again in 10 minutes
            self.failed = time.time()
        finally:
            self.loading = False

    def charts(self, ident):
        """(cycle, [[chart code, name, pdf name], ...]) in the FAA's order, or (None, state): pending, failed"""
        ident = ident.strip().upper()
        cyc = self.cycle()
        with self.lock:
            if self.cyc != cyc:
                if not self.loading and time.time() - self.failed > 600:
                    self.loading = True
                    threading.Thread(target=self.load_index, args=(cyc,), daemon=True).start()
                if self.cyc is None or self.loading:
                    return None, "pending" if self.loading else "failed"
            return self.cyc, self.index.get(ident, [])

    def get(self, ident):
        """(pdf bytes, None), or (None, state): pending (reading the cycle's index), none (no diagram), failed"""
        cyc, charts = self.charts(ident)
        if cyc is None:
            return None, charts
        name = next((c[2] for c in charts if c[0] == "APD"), None)
        if not name or not name.upper().endswith(".PDF") or "/" in name:
            return None, "none"
        path = os.path.join(self.dir, cyc, name)
        if not os.path.exists(path):
            try:
                req = urllib.request.Request(f"{self.BASE}{cyc}/{name}", headers={"User-Agent": "scope/1 (+https://github.com/kyleboas/scope)"})
                with urllib.request.urlopen(req, timeout=30) as r:
                    body = r.read()
                if not body.startswith(b"%PDF"):
                    return None, "failed"
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path + ".tmp", "wb") as f:
                    f.write(body)
                os.replace(path + ".tmp", path)
            except Exception:  # noqa: BLE001
                return None, "failed"
        with open(path, "rb") as f:
            return f.read(), None


class Procs:
    """US SIDs, STARs and approaches (FAA CIFP via tools/build_procs.py): {ICAO: {"p": [...], "f": {...}}}"""
    def __init__(self, airports):
        path = os.path.join(HERE, "livedata", "procs.json")
        self.by_id = json.load(open(path, encoding="utf-8")) if os.path.exists(path) else {}
        self.where = []
        for ident, d in self.by_id.items():
            a = airports.by_id.get(ident)
            p = (a[5], a[6]) if a else next((r[3] or r[4])[0] for r in d["p"])
            if p:
                self.where.append((ident, p[0], p[1]))
        self.cache = {}

    def area(self, lat, lon, nm, want=""):
        """the procedures of the airports within nm (nearest 40), plus `want` wherever it is"""
        nm = min(nm, 120)
        near = sorted((gc_nm(lat, lon, la, lo), i) for i, la, lo in self.where if abs(la - lat) < nm / 60 + 0.1 and gc_nm(lat, lon, la, lo) <= nm)
        ids = [i for _, i in near[:40]]
        want = want.strip().upper()
        if want in self.by_id and want not in ids:
            ids.append(want)
        return {i: self.by_id[i] for i in ids}


